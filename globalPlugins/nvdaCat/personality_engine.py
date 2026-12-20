"""貓咪性格與情緒引擎：掌管作息、心情起伏、隨機耐性、吃飽拒吃與長期性格養成。

這個模組把貓咪「活生生的脾氣」拆成清楚的規則：
1. 依真實時鐘分成清晨迎接、上午清醒、下午打盹、傍晚好動與深夜跑酷五種生理時段。
2. 每次摸頭能忍幾下都不固定，讓玩家無法背板，真正體驗猜貓咪心情的樂趣。
3. 搖零食袋不是萬靈丹，吃太飽（飽足度 >= 85）時會聞一聞直接走掉。
4. 很久沒理牠時，會依每隻貓品種天生的個性躲起來，必須用對應的哄騙方式才肯出來。
5. 互動頻率會依貓咪當下的精神、心情與你打字的活躍程度動態調整。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import datetime
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .cat_profile import (
	CatProfile,
	EMOTIONAL_STATE_LABELS,
	GIFT_CATALOG,
	MILESTONE_CATALOG,
	PET_ZONE_LABELS,
	ROOM_SPOTS,
	SLEEP_POSES,
	TRICK_CATALOG,
	UNLOCK_RULES,
)

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> int:
	"""將數值安全夾在指定範圍內並轉為整數，避免超出 0 到 100。"""
	return int(round(max(low, min(high, value))))


# 貓咪三種生理活動狀態：清醒活躍、安靜窩著放空、熟睡打盹
ACTIVITY_MODES: Tuple[str, ...] = ("awake", "lounging", "sleeping")
ACTIVITY_MODE_LABELS: Dict[str, str] = {
	"awake": _("清醒活躍中"),
	"lounging": _("安靜窩著放空中"),
	"sleeping": _("熟睡打盹中"),
}


@dataclass
class DailyDiary:
	"""紀錄今天一天當中，你和貓咪一起經歷了哪些大小互動。"""

	date: str = ""
	keystrokes: int = 0
	pet_count: int = 0
	meals_fed: int = 0
	care_count: int = 0
	mischief_stopped: int = 0
	wand_games_played: int = 0
	pomodoros_done: int = 0
	gifts_given: int = 0
	tricks_practiced: int = 0
	hide_seek_wins: int = 0
	deletes: int = 0
	app_activity: Dict[str, int] = field(default_factory=dict)

	@classmethod
	def from_dict(cls, raw: Optional[Dict[str, object]]) -> "DailyDiary":
		"""從 JSON 存檔還原今日小日記，若沒有資料就建立空白日記。"""
		if not isinstance(raw, dict):
			return cls()
		raw_activity = raw.get("app_activity")
		app_activity: Dict[str, int] = {}
		if isinstance(raw_activity, dict):
			for k, v in raw_activity.items():
				try:
					cnt = int(v)  # type: ignore[arg-type]
					if cnt > 0:
						app_activity[str(k)] = cnt
				except (TypeError, ValueError):
					pass
		return cls(
			date=str(raw.get("date", "")),
			keystrokes=max(0, int(raw.get("keystrokes", 0))),
			pet_count=max(0, int(raw.get("pet_count", 0))),
			meals_fed=max(0, int(raw.get("meals_fed", 0))),
			care_count=max(0, int(raw.get("care_count", 0))),
			mischief_stopped=max(0, int(raw.get("mischief_stopped", 0))),
			wand_games_played=max(0, int(raw.get("wand_games_played", 0))),
			pomodoros_done=max(0, int(raw.get("pomodoros_done", 0))),
			gifts_given=max(0, int(raw.get("gifts_given", 0))),
			tricks_practiced=max(0, int(raw.get("tricks_practiced", 0))),
			hide_seek_wins=max(0, int(raw.get("hide_seek_wins", 0))),
			deletes=max(0, int(raw.get("deletes", 0))),
			app_activity=app_activity,
		)


_KNOWN_PERSONALITY_FIELDS = frozenset({
	"mood",
	"energy",
	"satiety",
	"affinity",
	"playful",
	"clingy",
	"tsundere",
	"hiding",
	"hiding_reason",
	"recovery_progress",
	"pet_count",
	"pet_patience_limit",
	"focus_mode",
	"focus_started_ts",
	"last_interaction_ts",
	"last_decay_ts",
	"room_x",
	"room_y",
	"current_spot",
	"litter_cleanliness",
	"groom_level",
	"companionship_days",
	"last_active_date",
	"collected_gifts",
	"unlocked_items",
	"wand_best_score",
	"last_special_event_date",
	"trick_mastery",
	"emotional_state",
	"emotional_until_ts",
	"pending_hide_seek_spot",
	"last_catnip_date",
	"catnip_until_ts",
	"jealous_active",
	"chat_streak",
	"last_chat_ts",
	"butt_pat_count",
	"sleep_pose",
	"free_belly_until_ts",
	"last_goodnight_date",
	"memories",
	"diary",
	"activity_mode",
	"mode_until_ts",
	"pending_play_invite",
	"play_invite_until_ts",
	"fetch_best_streak",
	"litter_frac",
	"groom_frac",
	"nail_level",
	"teeth_level",
	"bath_level",
	"weight_g",
	"last_health_check_date",
	"knead_until_ts",
	"last_knead_ts",
	"perfect_strokes",
	"neighbor_visits",
})


@dataclass
class PersonalityState:
	"""記錄貓咪目前的生理狀態、後天養成性格、位置與收藏進度。"""

	mood: int = 72
	energy: int = 70
	satiety: int = 55
	affinity: int = 25
	playful: int = 55
	clingy: int = 55
	tsundere: int = 45
	hiding: bool = False
	hiding_reason: str = ""
	recovery_progress: int = 0
	pet_count: int = 0
	pet_patience_limit: int = 3
	focus_mode: bool = False
	focus_started_ts: Optional[float] = None
	last_interaction_ts: float = 0.0
	last_decay_ts: float = 0.0
	room_x: float = 0.75
	room_y: float = 0.45
	current_spot: str = "desk_right"
	litter_cleanliness: int = 90
	groom_level: int = 85
	companionship_days: int = 1
	last_active_date: str = ""
	collected_gifts: List[str] = field(default_factory=list)
	unlocked_items: List[str] = field(default_factory=list)
	wand_best_score: int = 0
	last_special_event_date: str = ""
	trick_mastery: Dict[str, int] = field(default_factory=dict)
	emotional_state: str = "normal"
	emotional_until_ts: float = 0.0
	pending_hide_seek_spot: Optional[str] = None
	last_catnip_date: str = ""
	catnip_until_ts: float = 0.0
	jealous_active: bool = False
	chat_streak: int = 0
	last_chat_ts: float = 0.0
	butt_pat_count: int = 0
	sleep_pose: str = ""
	free_belly_until_ts: float = 0.0
	last_goodnight_date: str = ""
	memories: List[Dict[str, str]] = field(default_factory=list)
	diary: DailyDiary = field(default_factory=DailyDiary)
	activity_mode: str = "awake"
	mode_until_ts: float = 0.0
	pending_play_invite: bool = False
	play_invite_until_ts: float = 0.0
	fetch_best_streak: int = 0
	# 貓砂與毛髮每次只掉不到 1 點，用小數餘量累積，避免被四捨五入吃掉而永遠不變髒
	litter_frac: float = 0.0
	groom_frac: float = 0.0
	# 指甲長度、牙齒清潔、身體乾淨度（100 最好）與體重（公克）都用浮點數慢慢變化
	nail_level: float = 85.0
	teeth_level: float = 85.0
	bath_level: float = 85.0
	weight_g: float = 4200.0
	last_health_check_date: str = ""
	# 貓咪跳上來踩奶討摸的回應期限，以及上一次踩奶時間與累計完美順毛次數
	knead_until_ts: float = 0.0
	last_knead_ts: float = 0.0
	perfect_strokes: int = 0
	neighbor_visits: int = 0
	extra_fields: Dict[str, Any] = field(default_factory=dict)

	def to_dict(self) -> Dict[str, object]:
		"""把目前情緒與養成狀態轉成字典，並保留未來擴充欄位避免升級遺失。"""
		data = asdict(self)
		extra = data.pop("extra_fields", {})
		merged: Dict[str, object] = dict(extra) if isinstance(extra, dict) else {}
		merged.update(data)
		return merged

	@classmethod
	def from_dict(cls, data: Dict[str, object], profile: CatProfile) -> "PersonalityState":
		"""從 JSON 存檔還原狀態；相容舊版存檔，缺少的新欄位會補預設值且保留未知欄位。"""
		spot = str(data.get("current_spot", "desk_right"))
		if spot not in ROOM_SPOTS:
			spot = "desk_right"
		extra_fields = {
			str(k): v for k, v in data.items()
			if str(k) not in _KNOWN_PERSONALITY_FIELDS
		}
		return cls(
			mood=int(data.get("mood", 72)),
			energy=int(data.get("energy", 70)),
			satiety=int(data.get("satiety", 55)),
			affinity=int(data.get("affinity", 25)),
			playful=int(data.get("playful", profile.initial_playful)),
			clingy=int(data.get("clingy", profile.initial_clingy)),
			tsundere=int(data.get("tsundere", profile.initial_tsundere)),
			hiding=bool(data.get("hiding", False)),
			hiding_reason=str(data.get("hiding_reason", "")),
			recovery_progress=int(data.get("recovery_progress", 0)),
			pet_count=int(data.get("pet_count", 0)),
			pet_patience_limit=max(2, min(5, int(data.get("pet_patience_limit", 3)))),
			focus_mode=bool(data.get("focus_mode", False)),
			focus_started_ts=(
				float(data["focus_started_ts"])
				if data.get("focus_started_ts") is not None
				else None
			),
			last_interaction_ts=float(data.get("last_interaction_ts", 0.0)),
			last_decay_ts=float(data.get("last_decay_ts", 0.0)),
			room_x=float(data.get("room_x", 0.75)),
			room_y=float(data.get("room_y", 0.45)),
			current_spot=spot,
			litter_cleanliness=_clamp(float(data.get("litter_cleanliness", 90))),
			groom_level=_clamp(float(data.get("groom_level", 85))),
			companionship_days=max(1, int(data.get("companionship_days", 1))),
			last_active_date=str(data.get("last_active_date", "")),
			collected_gifts=[str(item) for item in (data.get("collected_gifts") or [])],
			unlocked_items=[str(item) for item in (data.get("unlocked_items") or [])],
			wand_best_score=max(0, int(data.get("wand_best_score", 0))),
			last_special_event_date=str(data.get("last_special_event_date", "")),
			trick_mastery={
				str(k): _clamp(float(v))
				for k, v in (data.get("trick_mastery") or {}).items()
				if str(k) in TRICK_CATALOG
			} if isinstance(data.get("trick_mastery"), dict) else {},
			emotional_state=(
				str(data.get("emotional_state", "normal"))
				if str(data.get("emotional_state", "normal")) in EMOTIONAL_STATE_LABELS
				else "normal"
			),
			emotional_until_ts=float(data.get("emotional_until_ts", 0.0)),
			pending_hide_seek_spot=(
				str(data["pending_hide_seek_spot"])
				if data.get("pending_hide_seek_spot")
				else None
			),
			last_catnip_date=str(data.get("last_catnip_date", "")),
			catnip_until_ts=float(data.get("catnip_until_ts", 0.0)),
			jealous_active=bool(data.get("jealous_active", False)),
			chat_streak=max(0, int(data.get("chat_streak", 0))),
			last_chat_ts=float(data.get("last_chat_ts", 0.0)),
			butt_pat_count=max(0, int(data.get("butt_pat_count", 0))),
			sleep_pose=str(data.get("sleep_pose", "")),
			free_belly_until_ts=float(data.get("free_belly_until_ts", 0.0)),
			last_goodnight_date=str(data.get("last_goodnight_date", "")),
			memories=[
				{"id": str(m.get("id", "")), "date": str(m.get("date", "")), "title": str(m.get("title", ""))}
				for m in (data.get("memories") or [])
				if isinstance(m, dict) and m.get("id")
			],
			diary=DailyDiary.from_dict(data.get("diary") if isinstance(data.get("diary"), dict) else None),
			activity_mode=(
				str(data.get("activity_mode", "awake"))
				if str(data.get("activity_mode", "awake")) in ACTIVITY_MODES
				else "awake"
			),
			mode_until_ts=float(data.get("mode_until_ts", 0.0) or 0.0),
			pending_play_invite=bool(data.get("pending_play_invite", False)),
			play_invite_until_ts=float(data.get("play_invite_until_ts", 0.0) or 0.0),
			fetch_best_streak=max(0, int(data.get("fetch_best_streak", 0) or 0)),
			litter_frac=max(0.0, min(0.99, float(data.get("litter_frac", 0.0) or 0.0))),
			groom_frac=max(0.0, min(0.99, float(data.get("groom_frac", 0.0) or 0.0))),
			nail_level=max(0.0, min(100.0, float(data.get("nail_level", 85.0)))),
			teeth_level=max(0.0, min(100.0, float(data.get("teeth_level", 85.0)))),
			bath_level=max(0.0, min(100.0, float(data.get("bath_level", 85.0)))),
			weight_g=max(2500.0, min(8000.0, float(data.get("weight_g", 4200.0)))),
			last_health_check_date=str(data.get("last_health_check_date", "")),
			knead_until_ts=float(data.get("knead_until_ts", 0.0) or 0.0),
			last_knead_ts=float(data.get("last_knead_ts", 0.0) or 0.0),
			perfect_strokes=max(0, int(data.get("perfect_strokes", 0) or 0)),
			neighbor_visits=max(0, int(data.get("neighbor_visits", 0) or 0)),
			extra_fields=extra_fields,
		)


class PersonalityEngine:
	"""負責運算貓咪所有情緒反應、性格漂移與作息變化的核心引擎。"""

	SATIETY_REFUSAL_THRESHOLD = 85
	NEGLECT_HIDE_SECONDS = 48 * 3600  # 超過 48 小時沒理牠且未開專注模式，就會生氣躲起來

	def __init__(
		self,
		profile: CatProfile,
		state: Optional[PersonalityState] = None,
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
		hour_provider: Optional[Callable[[], int]] = None,
		date_provider: Optional[Callable[[], str]] = None,
	):
		self.profile = profile
		self.rng = rng or random.Random()
		self.clock = clock or time.time
		self.hour_provider = hour_provider or (lambda: datetime.datetime.now().hour)
		self.date_provider = date_provider or (lambda: datetime.date.today().isoformat())

		now = self.clock()
		if state is None:
			self.state = PersonalityState(
				playful=profile.initial_playful,
				clingy=profile.initial_clingy,
				tsundere=profile.initial_tsundere,
				last_interaction_ts=now,
				last_decay_ts=now,
				last_active_date=self.date_provider(),
			)
			self.state.pet_patience_limit = self.roll_pet_patience()
		else:
			self.state = state
			if self.state.last_interaction_ts <= 0:
				self.state.last_interaction_ts = now
			if self.state.last_decay_ts <= 0:
				self.state.last_decay_ts = now
			if not self.state.last_active_date:
				self.state.last_active_date = self.date_provider()
		# 精力值使用獨立的更新時間戳與小數累積器，避免跟著飽足度等條件重複加減同一段時間
		self._last_energy_update_ts: float = self.state.last_decay_ts if self.state.last_decay_ts > 0 else now
		self._energy_frac: float = 0.0
		self._last_wake_ts: float = -9999.0

	def get_circadian_phase(self, hour: Optional[int] = None) -> str:
		"""依照真實時間的小時數，判斷貓咪現在處於哪一個作息階段。"""
		current_hour = self.hour_provider() if hour is None else (hour % 24)
		if 6 <= current_hour <= 8:
			return "dawn_greeting"
		if 9 <= current_hour <= 12:
			return "morning_alert"
		if 13 <= current_hour <= 17:
			return "afternoon_nap"
		if 18 <= current_hour <= 22:
			return "evening_playful"
		return "midnight_zoomies"

	def get_circadian_label(self, phase: Optional[str] = None) -> str:
		"""將作息代號轉成小孩也聽得懂的白話狀態說明。"""
		target_phase = phase or self.get_circadian_phase()
		labels = {
			"dawn_greeting": _("剛起床想討早餐"),
			"morning_alert": _("精神不錯四處巡邏"),
			"afternoon_nap": _("下午想找角落睡午覺"),
			"evening_playful": _("晚上精力充沛想玩耍"),
			"midnight_zoomies": _("深夜貓魂覺醒想暴衝"),
		}
		return labels.get(target_phase, _("在房間裡晃來晃去"))

	def update_time_decay(
		self,
		now_ts: Optional[float] = None,
		hunger_decay_factor: float = 1.0,
		litter_decay_factor: float = 1.0,
		comfort_bonus: int = 0,
	) -> Optional[str]:
		"""依經過的時間自然消化飽足度、調整作息精力，並套用設備升級減緩與舒適度加成。"""
		now = self.clock() if now_ts is None else now_ts
		elapsed_sec = max(0.0, now - self.state.last_decay_ts)
		if elapsed_sec > 0:
			elapsed_minutes = elapsed_sec / 60.0
			# 依時間流逝自然消化飽足度、慢慢弄亂毛髮與貓砂，升級設備可實際減緩消耗
			h_factor = max(0.2, float(hunger_decay_factor))
			l_factor = max(0.2, float(litter_decay_factor))
			satiety_drop = elapsed_minutes * 0.25 * h_factor
			litter_drop = elapsed_minutes * 0.06 * l_factor
			groom_drop = elapsed_minutes * 0.04
			if satiety_drop >= 1.0 or litter_drop >= 1.0 or groom_drop >= 1.0:
				self.state.satiety = _clamp(self.state.satiety - satiety_drop)
				litter_total = self.state.litter_frac + litter_drop
				litter_whole = int(litter_total)
				self.state.litter_frac = litter_total - litter_whole
				self.state.litter_cleanliness = _clamp(self.state.litter_cleanliness - litter_whole)
				groom_total = self.state.groom_frac + groom_drop
				groom_whole = int(groom_total)
				self.state.groom_frac = groom_total - groom_whole
				self.state.groom_level = _clamp(self.state.groom_level - groom_whole)
				# 指甲長長、牙齒變髒、身上變臭與體重自然消耗（每分鐘小量變化，浮點累積不遺失）
				self.state.nail_level = max(0.0, self.state.nail_level - elapsed_minutes * 0.03)
				self.state.teeth_level = max(0.0, self.state.teeth_level - elapsed_minutes * 0.035)
				self.state.bath_level = max(0.0, self.state.bath_level - elapsed_minutes * 0.015)
				self.state.weight_g = max(3200.0, self.state.weight_g - elapsed_minutes * 0.05)
				# 房間舒適度高時，隨著時間流逝心情會微幅往上回暖
				if comfort_bonus >= 20 and elapsed_minutes >= 20.0:
					mood_lift = min(3.0, (comfort_bonus / 35.0) * (elapsed_minutes / 60.0))
					self.state.mood = _clamp(self.state.mood + mood_lift)
				self.state.last_decay_ts = now

			# 熟睡或放空窩著時優先自然回復體力，否則才依生理時段緩慢調整精力（獨立時間戳避免重複計算）
			if now < self._last_energy_update_ts:
				self._last_energy_update_ts = now
				energy_elapsed_sec = 0.0
			else:
				energy_elapsed_sec = max(0.0, now - self._last_energy_update_ts)
				self._last_energy_update_ts = now
			energy_elapsed_min = energy_elapsed_sec / 60.0
			if energy_elapsed_min > 0:
				if self.state.activity_mode == "sleeping":
					delta = energy_elapsed_min * 2.2
				elif self.state.activity_mode == "lounging":
					delta = energy_elapsed_min * 0.8
				else:
					phase = self.get_circadian_phase()
					phase_energy_target = {
						"dawn_greeting": 75,
						"morning_alert": 72,
						"afternoon_nap": 35,
						"evening_playful": 82,
						"midnight_zoomies": 92,
					}[phase]
					drift_step = min(1.0, energy_elapsed_min / 30.0)
					delta = (phase_energy_target - (self.state.energy + self._energy_frac)) * drift_step
				self._energy_frac += delta
				if abs(self._energy_frac) >= 1.0:
					whole = int(self._energy_frac)
					self._energy_frac -= whole
					self.state.energy = _clamp(self.state.energy + whole)
					if self.state.energy in (0, 100):
						self._energy_frac = 0.0

		# 如果非專注模式下超過 48 小時沒互動，貓咪就會委屈躲進房間角落
		neglect_sec = max(0.0, now - self.state.last_interaction_ts)
		if not self.state.focus_mode and not self.state.hiding and neglect_sec >= self.NEGLECT_HIDE_SECONDS:
			self.state.hiding = True
			self.state.hiding_reason = _("覺得太久沒被理會，躲到衣櫃角落生悶氣")
			self.state.recovery_progress = 0
			self.state.mood = _clamp(self.state.mood - 20)
			self.state.room_x = 2.2
			self.state.room_y = -2.0
			return "started_hiding"
		return None

	def get_activity_mode(self, now_ts: Optional[float] = None) -> str:
		"""回傳貓咪目前處於清醒、放空還是熟睡狀態，保證值一定合法。"""
		mode = str(getattr(self.state, "activity_mode", "awake"))
		return mode if mode in ACTIVITY_MODES else "awake"

	def get_activity_mode_label(self, now_ts: Optional[float] = None) -> str:
		"""將貓咪目前的休息或活動狀態轉成白話說明。"""
		return ACTIVITY_MODE_LABELS.get(self.get_activity_mode(now_ts), _("清醒活躍中"))

	def _pick_rest_spot(self) -> str:
		"""依貓咪個人寶座與膽量挑選最想窩著休息的地點。"""
		fav = self.profile.favorite_spot
		candidates = ["cardboard_box", "lap", "desk_left"]
		if self.profile.boldness <= 45:
			candidates.extend(["cardboard_box", "cardboard_box"])
		if fav in ("lap", "cardboard_box", "window_sill", "desk_right", "pc_vent"):
			candidates.extend([fav, fav])
		return self.rng.choice(candidates)

	def enter_rest_mode(
		self,
		mode: str,
		duration_sec: float,
		now_ts: Optional[float] = None,
		spot: Optional[str] = None,
	) -> Dict[str, object]:
		"""讓貓咪平穩切進「放空」或「熟睡」模式，停下來好好休息一段時間。"""
		now = self.clock() if now_ts is None else now_ts
		target_mode = mode if mode in ("lounging", "sleeping") else "lounging"
		safe_dur = max(60.0, min(1500.0, float(duration_sec)))
		self.state.activity_mode = target_mode
		self.state.mode_until_ts = now + safe_dur
		target_spot = spot if (spot and spot in ROOM_SPOTS) else self._pick_rest_spot()
		old_pos, new_pos = self.move_to_spot(target_spot)

		if target_mode == "sleeping":
			self.state.pending_play_invite = False
			self.state.play_invite_until_ts = 0.0
			self.rotate_sleep_pose()
			return {
				"event": "entered_sleep",
				"mode": "sleeping",
				"cue": "sleepy_sigh",
				"start_pos": old_pos,
				"pos": new_pos,
				"narration": _("{name}找了個舒服角落窩成毛球，慢慢進入夢鄉了。").format(name=self.profile.name),
			}
		return {
			"event": "entered_lounge",
			"mode": "lounging",
			"cue": "purr_soft",
			"start_pos": old_pos,
			"pos": new_pos,
			"narration": _("{name}逛累了，安靜趴在角落放空陪著你。").format(name=self.profile.name),
		}

	def wake_up(self, now_ts: Optional[float] = None, reason: str = "") -> bool:
		"""若貓咪正在熟睡或放空，將牠溫柔切回清醒狀態並設定下一段清醒時間。"""
		now = self.clock() if now_ts is None else now_ts
		cur = self.get_activity_mode(now)
		if cur == "awake":
			return False
		self.state.activity_mode = "awake"
		self.state.mode_until_ts = now + self.rng.uniform(720.0, 1200.0)
		self._last_wake_ts = now
		return True

	def evaluate_rest_cycle(
		self,
		now_ts: Optional[float] = None,
		presence_level: str = "normal",
	) -> Optional[Dict[str, object]]:
		"""推進清醒／放空／熟睡三態自然切換，讓貓咪會自己玩累休息、睡飽醒來。"""
		now = self.clock() if now_ts is None else now_ts
		if self.state.focus_mode or self.state.hiding:
			return None

		# 剛啟動或舊存檔尚未設定過週期計時器時，先給一段清醒時間，避免一啟動立刻睡著
		if self.state.mode_until_ts <= 0.0:
			self.state.mode_until_ts = now + self.rng.uniform(720.0, 1200.0)
			return None

		cur = self.get_activity_mode(now)
		sleep_ranges = {
			"high": (600.0, 900.0),
			"normal": (780.0, 1200.0),
			"low": (1080.0, 1500.0),
		}
		s_min, s_max = sleep_ranges.get(presence_level, (780.0, 1200.0))

		needs_urgent_wake = (self.state.satiety <= 20) or (self.state.litter_cleanliness <= 25)
		# 拉開入睡(<=75)與醒來(>=88)緩衝帶並加上醒後 2 分鐘冷卻，防止「睡著→立刻醒來」無限循環
		just_woke = (now - self._last_wake_ts) < 120.0
		can_sleep_now = (not needs_urgent_wake) and (self.state.energy <= 75) and (not just_woke)

		if cur == "sleeping":
			if now >= self.state.mode_until_ts or self.state.energy >= 88 or needs_urgent_wake:
				self.wake_up(now, reason="rested")
				return {
					"event": "woke_up",
					"mode": "awake",
					"cue": "stretch_yawn",
					"followup_cue": "trill_greet",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}睡飽伸了個大懶腰，打著哈欠準備起來活動了。").format(name=self.profile.name),
				}
			return None

		if cur == "lounging":
			if now >= self.state.mode_until_ts:
				if can_sleep_now and (self.state.energy <= 48 or self.get_circadian_phase() == "afternoon_nap"):
					return self.enter_rest_mode("sleeping", self.rng.uniform(s_min, s_max), now)
				self.wake_up(now, reason="refreshed")
				return {
					"event": "woke_up",
					"mode": "awake",
					"cue": "stretch_yawn",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}放空休息夠了，抖抖毛站起來在房間晃晃。").format(name=self.profile.name),
				}
			return None

		# 清醒中：若精力偏低、剛吃飽犯睏（且未滿精力）、或清醒段時間到了，自然轉入放空或熟睡
		emo = self.get_emotional_state(now)
		should_sleep = can_sleep_now and (
			self.state.energy <= 45
			or emo == "food_coma"
			or self.get_circadian_phase() == "afternoon_nap"
		)
		should_rest = (
			now >= self.state.mode_until_ts
			or self.state.energy <= 38
			or (emo == "food_coma" and can_sleep_now)
		)
		if should_rest:
			if should_sleep:
				return self.enter_rest_mode("sleeping", self.rng.uniform(s_min, s_max), now)
			return self.enter_rest_mode("lounging", self.rng.uniform(300.0, 600.0), now)
		return None

	def start_play_invite(self, duration_sec: float = 60.0, now_ts: Optional[float] = None) -> None:
		"""標記貓咪剛剛把玩具球推到主人手邊，接下來一段時間正等主人接球。"""
		now = self.clock() if now_ts is None else now_ts
		self.state.pending_play_invite = True
		self.state.play_invite_until_ts = now + max(15.0, float(duration_sec))

	def has_active_play_invite(self, now_ts: Optional[float] = None) -> bool:
		"""檢查貓咪推來的球是否還在等待主人回應，逾時便自動收回。"""
		if not self.state.pending_play_invite:
			return False
		now = self.clock() if now_ts is None else now_ts
		if self.state.play_invite_until_ts > 0.0 and now > self.state.play_invite_until_ts:
			self.state.pending_play_invite = False
			self.state.play_invite_until_ts = 0.0
			return False
		return True

	def clear_play_invite(self) -> None:
		"""清除待回應的邀玩旗標。"""
		self.state.pending_play_invite = False
		self.state.play_invite_until_ts = 0.0

	def get_personality_archetype(self) -> str:
		"""依後天漂移後的性格數值，判定這隻貓目前的個性稱號。"""
		traits = {
			"playful": self.state.playful,
			"clingy": self.state.clingy,
			"tsundere": self.state.tsundere,
		}
		top_trait = max(traits, key=traits.get)
		if traits[top_trait] < 55:
			return _("隨性自在貓")
		if top_trait == "playful":
			return _("拆家好動貓")
		if top_trait == "clingy":
			return _("黏人呼嚕怪")
		return _("高冷傲嬌貓")

	def get_affinity_level(self) -> Tuple[int, str]:
		"""把 0 到 100 的親密度換算成 1 到 5 級與白話關係說明。"""
		affinity = self.state.affinity
		if affinity < 20:
			return 1, _("剛認識的小室友")
		if affinity < 40:
			return 2, _("開始對你有好奇心")
		if affinity < 65:
			return 3, _("願意靠在你身邊的好夥伴")
		if affinity < 85:
			return 4, _("超喜歡你的黏踢踢朋友")
		return 5, _("把你當成全世界的靈魂毛球")

	def get_personality_style_key(self) -> str:
		"""綜合先天基因與後天性格，挑出這隻貓最有代表性的互動語氣類型。"""
		if self.profile.boldness <= 40 and self.state.playful < 72:
			return "shy"
		if self.profile.talkative >= 72 and self.state.tsundere < 68:
			return "chatty"
		traits = {
			"playful": self.state.playful,
			"clingy": self.state.clingy,
			"tsundere": self.state.tsundere,
		}
		top_trait = max(traits, key=traits.get)
		if top_trait == "tsundere" and traits[top_trait] >= 62:
			return "tsundere"
		if top_trait == "clingy" and traits[top_trait] >= 58:
			return "clingy"
		if top_trait == "playful" and traits[top_trait] >= 58:
			return "playful"
		return "chill"

	def get_personality_signature(self) -> str:
		"""產出一句白話好懂的個人特色簽名，讓人一聽就知道這隻貓跟別隻哪裡不一樣。"""
		archetype = self.get_personality_archetype()
		tags: List[str] = []
		if self.profile.talkative >= 70:
			tags.append(_("愛碎碎念的話癆"))
		elif self.profile.talkative <= 38:
			tags.append(_("安靜少叫的呼嚕派"))
		if self.profile.boldness >= 70:
			tags.append(_("膽大好奇"))
		elif self.profile.boldness <= 40:
			tags.append(_("慢熟小膽"))
		if self.profile.gluttony >= 72:
			tags.append(_("超貪吃"))
		elif self.profile.gluttony <= 38:
			tags.append(_("小鳥胃挑嘴"))

		loved_zones = [
			PET_ZONE_LABELS[z]
			for z, pref in self.profile.zone_preferences.items()
			if pref == "love" and z in PET_ZONE_LABELS
		]
		fav_spot_label = ROOM_SPOTS.get(self.profile.favorite_spot, ROOM_SPOTS["desk_right"])[1]
		tag_text = "、".join(tags) if tags else _("節奏剛好")
		love_text = _("，最愛被摸{zones}").format(zones="／".join(loved_zones)) if loved_zones else ""
		return _("{archetype}（{tags}），平常最愛窩在{spot}{love}").format(
			archetype=archetype,
			tags=tag_text,
			spot=fav_spot_label,
			love=love_text,
		)

	def get_belly_unlock_affinity(self) -> int:
		"""依肚子部位的先天喜好決定要多少親密度才肯給摸肚子，不怕癢的貓門檻較低。"""
		belly_pref = self.profile.zone_preferences.get("belly", "like")
		if belly_pref == "love":
			return 65
		if belly_pref == "ticklish":
			return 90
		return 80

	def get_treat_refusal_threshold(self) -> int:
		"""挑食小鳥胃的貓較早吃不下零食；貪吃貓則到標準門檻才停口。"""
		if self.profile.gluttony <= 38:
			return 80
		return self.SATIETY_REFUSAL_THRESHOLD

	def get_hungry_reminder_threshold(self) -> int:
		"""貪吃貓飽足度一掉到 36 以下就會急著推碗討飯；小鳥胃 20 以下才提醒。"""
		if self.profile.gluttony >= 70:
			return 36
		if self.profile.gluttony <= 38:
			return 20
		return 25

	def _apply_vocal_style(self, payload: Dict[str, object]) -> Dict[str, object]:
		"""依話癆度調整聲音節奏：話癆貓常接連多叫一聲，安靜貓改用輕呼嚕代替大聲喵。"""
		outcome = str(payload.get("outcome", ""))
		talkative = self.profile.talkative

		if talkative >= 70:
			if outcome in ("come_over", "dash_treat", "nose_boop_sweet", "ate_meal", "chat_sweet", "chat_curious"):
				if not payload.get("followup_cue"):
					payload["followup_cue"] = "trill_greet" if outcome != "chat_curious" else "meow_happy"
		elif talkative <= 38:
			if outcome == "lazy_reply" and payload.get("cue") == "meow_lazy":
				payload["cue"] = "sleepy_sigh"
			elif outcome == "chat_curious":
				payload["cue"] = "purr_soft"
			elif outcome == "chat_sweet":
				payload["cue"] = "nuzzle_purr"
		return payload

	def roll_pet_patience(self) -> int:
		"""每次重新抽一個隨機摸貓耐性（2 到 5 下之間），同時反映個性的忍耐傾向。"""
		base_choices = [2, 3, 4, 5]
		# 心情好、親密度高時，抽到較高耐性的機會略高，但依然保有低耐性的刺激感
		if self.profile.boldness <= 40 and self.state.affinity < 45:
			weights = [3, 3, 2, 1]
		elif self.state.mood >= 75 and self.state.affinity >= 50:
			weights = [1, 2, 3, 3]
		elif self.state.clingy >= 70 and self.state.mood >= 60:
			weights = [1, 2, 3, 4]
		elif self.state.mood <= 40 or self.state.tsundere >= 70:
			weights = [3, 3, 2, 1]
		else:
			weights = [2, 3, 3, 2]
		return self.rng.choices(base_choices, weights=weights, k=1)[0]

	def _drift_trait(self, trait_name: str, delta: int) -> None:
		"""讓性格數值隨日常互動慢慢變化，同時透過先天基因錨點保留每隻貓的天生底色。"""
		current = getattr(self.state, trait_name)
		anchor = int(getattr(self.profile, f"initial_{trait_name}", 50))
		floor_val = max(5, anchor - 32)
		ceil_val = min(99, anchor + 38)
		setattr(self.state, trait_name, _clamp(current + delta, floor_val, ceil_val))

	def _advance_hiding_recovery(self, action_style: str) -> Optional[Dict[str, object]]:
		"""當貓咪躲起來時，檢查玩家的哄騙方式是否合牠的個性。"""
		if not self.state.hiding:
			return None

		preferred = self.profile.breed.recovery_style
		# 合乎這隻貓個性的哄法一次 +2 進度，其他溫柔互動一次 +1 進度
		step = 2 if action_style == preferred else 1
		self.state.recovery_progress += step

		if self.state.recovery_progress >= 3:
			self.state.hiding = False
			self.state.hiding_reason = ""
			self.state.recovery_progress = 0
			self.state.mood = _clamp(self.state.mood + 18)
			self.state.affinity = _clamp(self.state.affinity + 4)
			self.state.room_x = 0.2
			self.state.room_y = 0.6
			return {
				"outcome": "recovered",
				"cue": "meow_happy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}終於原諒你，從角落跑回你腳邊了。").format(name=self.profile.name),
			}

		hint_by_style = {
			"treat": _("好像比較想聞零食的味道"),
			"pet": _("需要再輕輕摸摸牠安撫一下"),
			"calm_call": _("需要多叫幾聲溫柔哄牠"),
		}
		return {
			"outcome": "still_hiding",
			"cue": "meow_lazy",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("{name}探頭看了一下，{hint}。").format(
				name=self.profile.name,
				hint=hint_by_style.get(preferred, _("還有一點點生氣")),
			),
		}

	def handle_call(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""處理呼叫貓咪（NVDA+Alt+C）：依傲嬌度、膽量與個性語氣決定跑來、懶懶回應或不理你。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now

		if self.state.hiding:
			return self._advance_hiding_recovery("calm_call")  # type: ignore[return-value]

		woke_from_sleep = (self.get_activity_mode(now) == "sleeping")
		if woke_from_sleep:
			self.wake_up(now, reason="called")

		# 傲嬌度越高、慢熟還沒變熟、或正在小賭氣／吃飽想睡時，叫牠的反應會跟著延續變化
		cur_emotion = self.get_emotional_state(now)
		ignore_score = self.state.tsundere - (self.state.affinity * 0.4) - (self.state.mood * 0.2)
		if self.profile.boldness <= 40 and self.state.affinity < 45:
			ignore_score += 8.0
		if cur_emotion == "sulky":
			ignore_score += 22.0
		elif cur_emotion == "food_coma":
			ignore_score += 12.0
		elif cur_emotion in ("cozy", "excited"):
			ignore_score -= 18.0
		roll = self.rng.randint(1, 100)
		style = self.get_personality_style_key()

		if cur_emotion == "food_coma" and roll <= ignore_score:
			return self._apply_vocal_style({
				"outcome": "lazy_reply",
				"cue": "sleepy_sigh",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}剛吃飽懶洋洋的，瞇眼打了個哈欠回你一聲。").format(name=self.profile.name),
			})

		if roll > ignore_score:
			self.state.room_x = round(self.rng.uniform(-0.5, 0.5), 2)
			self.state.room_y = round(self.rng.uniform(0.4, 1.0), 2)
			self.state.mood = _clamp(self.state.mood + 5)
			self.state.affinity = _clamp(self.state.affinity + 2)
			self._drift_trait("clingy", 1)
			come_lines = {
				"shy": _("{name}小聲探頭確認只有你，才輕手輕腳靠到桌邊挨著你。"),
				"chatty": _("{name}一聽見你叫牠就邊喵邊布嚕嚕地碎念著一路小跑過來！"),
				"tsundere": _("{name}假裝剛好路過書桌順便停在你旁邊，嘴裡還不情願地咕噥一聲。"),
				"clingy": _("{name}開心甩著尾巴衝過來，直接用額頭撞進你手心大呼嚕。"),
				"playful": _("{name}像小彈簧一樣跳上桌邊，耳朵豎得高高準備要跟你玩了！"),
				"chill": _("{name}聽到你叫牠，小跑步湊到桌邊喵了一聲。"),
			}
			followup = "trill_greet" if style == "chatty" else "meow_happy"
			res = self._apply_vocal_style({
				"outcome": "come_over",
				"cue": "paw_steps",
				"followup_cue": followup,
				"pos": (self.state.room_x, self.state.room_y),
				"narration": come_lines.get(style, come_lines["chill"]).format(name=self.profile.name),
			})
			if woke_from_sleep:
				res["woke_up"] = True
				res["narration"] = _("被你從熟睡中叫醒，{text}").format(text=res["narration"])
			return res

		if roll > ignore_score * 0.45:
			self._drift_trait("tsundere", 1)
			lazy_lines = {
				"shy": _("{name}躲在原地對你輕輕呼嚕了一小聲，好像還想再觀察一下。"),
				"chatty": _("{name}大老遠回了一聲長長的「嗯～？」像在跟你隔空喊話。"),
				"tsundere": _("{name}從遠處懶洋洋回了一聲嗯，沒打算走過來。"),
				"clingy": _("{name}只是太懶得動，窩在原地微微翹起尾巴回應你。"),
				"playful": _("{name}正忙著盯地上某個角落，只抽空嗯了一小聲。"),
				"chill": _("{name}從遠處懶洋洋回了一聲嗯，沒打算走過來。"),
			}
			res = self._apply_vocal_style({
				"outcome": "lazy_reply",
				"cue": "meow_lazy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": lazy_lines.get(style, lazy_lines["chill"]).format(name=self.profile.name),
			})
			if woke_from_sleep:
				res["woke_up"] = True
				res["narration"] = _("被你從熟睡中叫醒，{text}").format(text=res["narration"])
			return res

		self._drift_trait("tsundere", 1)
		ignore_lines = {
			"shy": _("{name}耳朵動了一下又縮回去，安靜繼續躲在自己的小角落。"),
			"tsundere": _("{name}裝作沒聽到，只用力拍了兩下尾巴給你看。"),
		}
		res = self._apply_vocal_style({
			"outcome": "tail_ignore",
			"cue": "tail_thump",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": ignore_lines.get(style, _("{name}裝作沒聽到，只拍了兩下尾巴給你看。")).format(
				name=self.profile.name,
			),
		})
		if woke_from_sleep:
			res["woke_up"] = True
		return res

	def handle_treat_bag(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""處理搖零食袋（NVDA+Alt+T）：依貪吃度門檻決定吃太飽拒吃或衝過來大吃。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now

		woke_from_sleep = (self.get_activity_mode(now) == "sleeping")
		if self.state.satiety >= self.get_treat_refusal_threshold():
			if self.profile.gluttony >= 70:
				full_msg = _("{name}雖然吃太飽了，還是依依不捨聞了兩下零食袋才慢吞吞走開。").format(
					name=self.profile.name,
				)
			else:
				full_msg = _("{name}吃太飽了，聞一聞零食就掉頭走開。").format(name=self.profile.name)
			return self._apply_vocal_style({
				"outcome": "too_full",
				"cue": "treat_bag",
				"followup_cue": "sleepy_sigh",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": full_msg,
			})

		is_glutton = self.profile.gluttony >= 70
		self.state.satiety = _clamp(self.state.satiety + (32 if is_glutton else 28))
		self.state.mood = _clamp(self.state.mood + (15 if is_glutton else 12))
		self.state.affinity = _clamp(self.state.affinity + (5 if is_glutton else 4))

		if self.state.hiding:
			recovery = self._advance_hiding_recovery("treat")
			if recovery and recovery["outcome"] == "recovered":
				recovery["cue"] = "treat_bag"
				recovery["followup_cue"] = "paw_dash"
				return recovery
			if recovery:
				recovery["cue"] = "treat_bag"
				return recovery

		self.state.room_x = round(self.rng.uniform(-0.3, 0.3), 2)
		self.state.room_y = 0.5
		self._drift_trait("clingy", 1)
		# 如果剛才在賭氣，吃個小零食就會瞬間消氣變回正常心情
		if self.get_emotional_state(now) == "sulky":
			self.set_emotional_state("normal", 0.0, now)

		if is_glutton:
			treat_msg = _("{name}一聽見零食袋聲立刻開啟貪吃雷達，四腳打滑全速衝來大口吃光！").format(
				name=self.profile.name,
			)
		elif self.profile.gluttony <= 38:
			treat_msg = _("{name}慢條斯理湊過來聞了聞，才挑嘴小口咬走點心。").format(name=self.profile.name)
		else:
			treat_msg = _("{name}聽到零食袋聲音，滑步衝過來大口吃掉！").format(name=self.profile.name)

		if woke_from_sleep:
			self.wake_up(now, reason="treat_bag")
			treat_msg = _("被零食袋聲瞬間從睡夢中喚醒，{text}").format(text=treat_msg)

		res = self._apply_vocal_style({
			"outcome": "dash_treat",
			"cue": "treat_bag",
			"followup_cue": "paw_dash",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": treat_msg,
		})
		if woke_from_sleep:
			res["woke_up"] = True
		return res

	def handle_pet(self, zone: str = "head", now_ts: Optional[float] = None) -> Dict[str, object]:
		"""處理摸貓互動（NVDA+Alt+P）：包含隨機耐性翻臉與肚子摸摸的親密度規則。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now

		if self.state.hiding:
			return self._advance_hiding_recovery("pet")  # type: ignore[return-value]

		# 熟睡時輕摸頭或摸背不會驚醒牠，也不消耗摸摸耐性；摸下巴或肚子才會醒來
		if self.get_activity_mode(now) == "sleeping":
			if zone in ("head", "back"):
				self.state.mood = _clamp(self.state.mood + 5)
				self.state.affinity = _clamp(self.state.affinity + 3)
				self.record_diary("pet_count", 1)
				return {
					"outcome": "sleep_pet",
					"woke_up": False,
					"zone_preference": self.profile.zone_preferences.get(zone, "like"),
					"cue": "purr_soft",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("你輕輕摸了摸熟睡中的{name}，牠沒醒過來，只迷糊咕嚕一聲翻了個身繼續睡。").format(
						name=self.profile.name,
					),
				}
			self.wake_up(now, reason="pet_wake")

		# 摸肚子彩蛋規則：撒貓薄荷或「免費嚕肚肚特權」期間破例隨便摸；平常親密度沒到 80 以上立刻兔兔踢踢
		self.state.jealous_active = False
		if zone == "belly":
			if self.is_catnip_active(now) or self.is_free_belly_active(now):
				old_pos, lap_pos = self.move_to_spot("lap")
				self.state.mood = _clamp(self.state.mood + 8)
				self.state.affinity = _clamp(self.state.affinity + 4)
				self.record_diary("pet_count", 1)
				if self.is_catnip_active(now):
					msg = _("{name}還在貓薄荷微醺中，四腳朝天讓你隨便嚕肚子！").format(name=self.profile.name)
					outcome = "catnip_belly"
				else:
					msg = _("{name}今天大方賞你免費嚕肚肚特權！四腳朝天任你揉到開心。").format(name=self.profile.name)
					outcome = "free_belly"
				return {
					"outcome": outcome,
					"cue": "purr_loud",
					"start_pos": old_pos,
					"pos": lap_pos,
					"narration": msg,
				}
			belly_unlock = self.get_belly_unlock_affinity()
			if self.state.affinity < belly_unlock:
				self.state.mood = _clamp(self.state.mood - 6)
				self.state.room_x = 1.6
				self.state.room_y = -0.5
				return {
					"outcome": "belly_kick",
					"zone_preference": self.profile.zone_preferences.get("belly", "like"),
					"cue": "hiss_nip",
					"followup_cue": "startled_run",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("肚子是陷阱！{name}對你使出兔兔踢踢後溜走了。").format(name=self.profile.name),
				}
			if self.state.pet_count >= 2:
				self.state.pet_count = 0
				self.state.pet_patience_limit = self.roll_pet_patience()
				return {
					"outcome": "belly_limit",
					"cue": "tail_thump",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}讓你多摸兩秒肚子後，害羞地輕踢你的手。").format(name=self.profile.name),
				}

		self.state.pet_count += 1
		cur_emotion = self.get_emotional_state(now)
		# 軟綿綿黏人狀態時多忍 1 下，剛被摸翻臉的小賭氣狀態會少忍 1 下
		limit = self.state.pet_patience_limit
		if cur_emotion == "cozy":
			limit = min(6, limit + 1)
		elif cur_emotion == "sulky":
			limit = max(1, limit - 1)

		if self.state.pet_count < limit:
			old_pos, new_pos = self.move_to_spot("lap")
			zone_pref = self.profile.zone_preferences.get(zone, "like")
			extra_affinity = 4 if zone == "chin" else 3
			mood_gain = 6
			followup_cue: Optional[str] = None
			if zone_pref == "love":
				mood_gain = 9
				extra_affinity += 2
				followup_cue = "trill_greet"
			elif zone_pref == "ticklish":
				mood_gain = 2
				extra_affinity = 1
				followup_cue = "tail_thump"

			self.state.mood = _clamp(self.state.mood + mood_gain)
			self.state.affinity = _clamp(self.state.affinity + extra_affinity)
			self._drift_trait("clingy", 1)
			self.record_diary("pet_count", 1)
			if zone == "chin":
				self.set_emotional_state("cozy", 300.0, now)

			zone_label = PET_ZONE_LABELS.get(zone, _("這裡"))
			if zone == "chin":
				cue = "purr_loud"
				base_narration = _("{name}仰起頭讓你抓下巴，發出像小馬達的大呼嚕。").format(name=self.profile.name)
			elif zone == "back":
				cue = "stretch_yawn"
				base_narration = _("順著背摸下去，{name}舒服地伸了個大懶腰。").format(name=self.profile.name)
			else:
				cue = "purr_loud" if self.state.affinity >= 60 else "nuzzle_purr"
				base_narration = _("{name}主動用頭頂蹭你的手心，發出安心呼嚕聲。").format(name=self.profile.name)

			if zone_pref == "love":
				narration = _("{base}（摸到牠最愛的{zone}，爽得呼嚕再大聲一倍！）").format(
					base=base_narration,
					zone=zone_label,
				)
			elif zone_pref == "ticklish":
				narration = _("{name}對被摸{zone}有點怕癢敏感，一邊勉強忍住一邊輕拍尾巴。").format(
					name=self.profile.name,
					zone=zone_label,
				)
			else:
				narration = base_narration

			payload: Dict[str, object] = {
				"outcome": "purr",
				"zone_preference": zone_pref,
				"cue": cue,
				"start_pos": old_pos,
				"pos": new_pos,
				"narration": narration,
			}
			if followup_cue:
				payload["followup_cue"] = followup_cue
			return payload

		if self.state.pet_count == limit:
			return {
				"outcome": "warning",
				"cue": "tail_thump",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}耐性快沒了，尾巴用力拍了一下地板警告你。").format(name=self.profile.name),
			}

		# 超過隨機耐性上限：直接翻臉輕咬並跑去房間遠處，同時重抽下次耐性
		self.state.pet_count = 0
		self.state.pet_patience_limit = self.roll_pet_patience()
		self.state.mood = _clamp(self.state.mood - 12)
		self.state.room_x = 2.4
		self.state.room_y = -1.8
		self._drift_trait("tsundere", 2)
		self.set_emotional_state("sulky", 300.0, now)
		return {
			"outcome": "bite_escape",
			"cue": "hiss_nip",
			"followup_cue": "startled_run",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("摸太多次啦！{name}哈了一聲輕咬你一口，氣噗噗跑去遠處角落。").format(
				name=self.profile.name,
			),
		}

	def enter_focus_mode(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""開啟專注模式（NVDA+Alt+Q）：貓咪乖乖走到房間角落趴下，停止打擾你。"""
		now = self.clock() if now_ts is None else now_ts
		self.state.focus_mode = True
		self.state.focus_started_ts = now
		self.state.room_x = -2.1
		self.state.room_y = -1.6
		return {
			"outcome": "focus_on",
			"cue": "paw_steps",
			"followup_cue": "sleepy_sigh",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("已開啟專注模式，{name}乖乖走去角落趴下了。").format(name=self.profile.name),
		}

	def exit_focus_mode(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""關閉專注模式：依照冷落貓咪的時間長短，觸發不同程度的抱怨或迎接。"""
		now = self.clock() if now_ts is None else now_ts
		started = self.state.focus_started_ts or now
		focused_sec = max(0.0, now - started)
		self.state.focus_mode = False
		self.state.focus_started_ts = None
		self.state.last_interaction_ts = now
		self.state.room_x = 0.2
		self.state.room_y = 0.6

		if focused_sec < 600:
			return {
				"outcome": "focus_off_calm",
				"cue": "meow_happy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("結束專注模式，{name}伸個懶腰走過來找你。").format(name=self.profile.name),
			}

		if focused_sec < 3600:
			self._drift_trait("tsundere", 1)
			return {
				"outcome": "focus_off_grumpy",
				"cue": "meow_complain",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("你專心好久喔！{name}對著你小聲抱怨喵了好幾聲。").format(name=self.profile.name),
			}

		self.state.mood = _clamp(self.state.mood - 8)
		self._drift_trait("tsundere", 2)
		return {
			"outcome": "focus_off_dramatic",
			"cue": "paw_dash",
			"followup_cue": "meow_complain",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("太久沒理牠了！{name}氣呼呼衝過來大聲抗議討抱抱。").format(name=self.profile.name),
		}

	def record_gift(self, gift_id: str) -> List[str]:
		"""把貓咪送的禮物放進圖鑑，並檢查有沒有達到解鎖新內容與新家具的條件。"""
		if gift_id in GIFT_CATALOG and gift_id not in self.state.collected_gifts:
			self.state.collected_gifts.append(gift_id)
		self.record_diary("gifts_given", 1)

		newly_unlocked: List[str] = []
		gift_count = len(self.state.collected_gifts)
		for rule in UNLOCK_RULES:
			if rule.unlock_id in self.state.unlocked_items:
				continue
			match_id = rule.required_gift_id and rule.required_gift_id in self.state.collected_gifts
			match_count = rule.required_gift_count > 0 and gift_count >= rule.required_gift_count
			if match_id or match_count:
				self.state.unlocked_items.append(rule.unlock_id)
				newly_unlocked.append(rule.title)
		return newly_unlocked

	def touch_companionship_day(self) -> int:
		"""檢查是不是新的一天，是的話就把你們一起陪伴的天數加一，並記錄 7／30 天紀念。"""
		today = self.date_provider()
		if today != self.state.last_active_date:
			self.state.last_active_date = today
			self.state.companionship_days += 1
		if self.state.companionship_days >= 7:
			self.record_milestone("days_7")
		if self.state.companionship_days >= 30:
			self.record_milestone("days_30")
		return self.state.companionship_days

	def move_to_spot(self, spot_id: str) -> Tuple[Tuple[float, float], Tuple[float, float]]:
		"""讓貓咪在房間裡移動到指定地點，並回傳起點與終點座標方便播移動音效。"""
		old_pos = (self.state.room_x, self.state.room_y)
		coords, _label = ROOM_SPOTS.get(spot_id, ROOM_SPOTS["desk_right"])
		self.state.current_spot = spot_id if spot_id in ROOM_SPOTS else "desk_right"
		self.state.room_x = coords[0]
		self.state.room_y = coords[1]
		return old_pos, coords

	def get_current_spot_label(self) -> str:
		"""取得貓咪目前待在房間哪個角落的白話名稱。"""
		return ROOM_SPOTS.get(self.state.current_spot, ROOM_SPOTS["desk_right"])[1]

	def handle_feed_meal(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""餵貓咪吃正餐（NVDA+Alt+F）：會跑去飯碗大口啃乾糧並喝水。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.touch_companionship_day()
		self.state.last_interaction_ts = now

		if self.state.satiety >= 90:
			return {
				"outcome": "meal_full",
				"cue": "meow_lazy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}肚子還飽飽的，聞一聞飯碗就先去散步了。").format(name=self.profile.name),
			}

		woke_from_sleep = self.wake_up(now, reason="feed_meal")
		old_pos, bowl_pos = self.move_to_spot("food_bowl")
		self.state.satiety = _clamp(self.state.satiety + 45)
		self.state.mood = _clamp(self.state.mood + 14)
		self.state.affinity = _clamp(self.state.affinity + 5)
		self._drift_trait("clingy", 1)
		self.record_diary("meals_fed", 1)
		self.state.weight_g = min(8000.0, self.state.weight_g + 15.0)
		self.set_emotional_state("food_coma", 300.0, now)

		if self.state.hiding:
			recovery = self._advance_hiding_recovery("treat")
			if recovery and recovery["outcome"] == "recovered":
				recovery["cue"] = "eat_crunch"
				recovery["followup_cue"] = "drink_lap"
				recovery["start_pos"] = old_pos
				recovery["pos"] = bowl_pos
				return recovery

		meal_msg = _("{name}跑去飯碗咔滋咔滋吃飽，還順便喝了幾口水。").format(name=self.profile.name)
		if woke_from_sleep:
			meal_msg = _("被開飯聲從夢裡叫醒，{text}").format(text=meal_msg)
		res: Dict[str, object] = {
			"outcome": "ate_meal",
			"cue": "eat_crunch",
			"followup_cue": "drink_lap",
			"start_pos": old_pos,
			"pos": bowl_pos,
			"followup_pos": ROOM_SPOTS["water_bowl"][0],
			"narration": meal_msg,
		}
		if woke_from_sleep:
			res["woke_up"] = True
		return res

	def handle_care_routine(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""日常照護（NVDA+Alt+G）：貓砂太髒會先清貓砂，否則幫牠舒舒服服梳毛。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.touch_companionship_day()
		self.state.last_interaction_ts = now

		if self.state.litter_cleanliness <= 65:
			old_pos, box_pos = self.move_to_spot("litter_box")
			self.state.litter_cleanliness = 100
			self.state.mood = _clamp(self.state.mood + 10)
			self.state.affinity = _clamp(self.state.affinity + 3)
			self.record_diary("care_count", 1)
			_prev_pos, desk_pos = self.move_to_spot("desk_left")
			return {
				"outcome": "cleaned_litter",
				"cue": "litter_scoop",
				"followup_cue": "paw_dash",
				"start_pos": old_pos,
				"pos": box_pos,
				"followup_pos": desk_pos,
				"narration": _("你幫{name}清好貓砂盆了，牠開心地衝回書桌旁感謝你！").format(name=self.profile.name),
			}

		old_pos, lap_pos = self.move_to_spot("lap")
		self.state.groom_level = 100
		self.state.mood = _clamp(self.state.mood + 12)
		self.state.affinity = _clamp(self.state.affinity + 4)
		self._drift_trait("clingy", 1)
		self.record_diary("care_count", 1)
		return {
			"outcome": "brushed_fur",
			"cue": "brush_fur",
			"followup_cue": "purr_loud",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": _("你幫{name}把毛梳得蓬鬆柔順，牠窩在你腿上呼嚕得超滿足。").format(name=self.profile.name),
		}

	def check_care_reminder(self) -> Optional[Dict[str, object]]:
		"""當貓咪餓了、想清貓砂或毛太亂需要梳毛時，主動跑過來輕聲提醒你照顧牠。"""
		if self.state.focus_mode or self.state.hiding:
			return None
		if self.state.satiety <= self.get_hungry_reminder_threshold():
			old_pos, bowl_pos = self.move_to_spot("food_bowl")
			hungry_msg = (
				_("{name}激動地把空飯碗推得叮噹響，大聲催促貪吃時間到啦！")
				if self.profile.gluttony >= 70
				else _("{name}跑去推了推空飯碗，喵了一聲提醒你牠餓了。")
			)
			return {
				"outcome": "hungry_reminder",
				"cue": "bowl_clink",
				"followup_cue": "meow_complain",
				"start_pos": old_pos,
				"pos": bowl_pos,
				"narration": hungry_msg.format(name=self.profile.name),
			}
		if self.state.litter_cleanliness <= 30:
			old_pos, box_pos = self.move_to_spot("litter_box")
			return {
				"outcome": "litter_reminder",
				"cue": "litter_dig",
				"start_pos": old_pos,
				"pos": box_pos,
				"narration": _("{name}在貓砂盆裡刨了半天，好像想請你幫忙清一下。").format(name=self.profile.name),
			}
		if self.state.groom_level <= 30:
			old_pos, lap_pos = self.move_to_spot("lap")
			return {
				"outcome": "groom_reminder",
				"cue": "nuzzle_purr",
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _("{name}跳過來蹭蹭你的手背，毛有點亂想給你梳一梳。").format(name=self.profile.name),
			}
		return None

	def evaluate_welcome_home(
		self,
		away_seconds: float,
		offline_story: str,
		now_ts: Optional[float] = None,
	) -> Optional[Dict[str, object]]:
		"""離開電腦一陣子再回來時，貓咪會衝過來迎接並分享牠自己剛剛在房間幹嘛。"""
		if away_seconds < 900:
			return None
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.touch_companionship_day()
		self.state.last_interaction_ts = now
		if self.state.focus_mode or self.state.hiding:
			return None

		old_pos, desk_pos = self.move_to_spot("desk_right")
		self.state.mood = _clamp(self.state.mood + 8)
		self.state.affinity = _clamp(self.state.affinity + 2)
		style = self.get_personality_style_key()
		if away_seconds >= 14400:
			long_greetings = {
				"shy": _("好久沒見你了！{name}先探頭確認是你，才小跑過來輕碰你的手。{story}"),
				"chatty": _("好久沒見你了！{name}飛奔過來一邊連續布嚕嚕抱怨一邊蹭你。{story}"),
				"tsundere": _("好久沒見你了！{name}故意慢兩拍走回桌邊假裝順路，尾巴卻晃個不停。{story}"),
				"clingy": _("好久沒見你了！{name}聽到動靜馬上飛撲過來緊緊黏在你腿上大呼嚕。{story}"),
			}
			greeting = long_greetings.get(
				style,
				_("好久沒見你了！{name}聽到動靜馬上飛奔過來迎接你。{story}"),
			).format(name=self.profile.name, story=offline_story)
			cue = "welcome_home"
		else:
			short_greetings = {
				"shy": _("歡迎回來！{name}悄悄從角落探出頭靠近桌邊。{story}"),
				"chatty": _("歡迎回來！{name}跑回桌邊熱情喵了好幾聲告訴你剛剛的事。{story}"),
				"tsundere": _("歡迎回來！{name}淡淡瞄了你一眼，尾巴卻誠實地勾住你的手腕。{story}"),
			}
			greeting = short_greetings.get(
				style,
				_("歡迎回來！{name}跑回桌邊蹭你一下。{story}"),
			).format(name=self.profile.name, story=offline_story)
			cue = "welcome_home"
		return {
			"outcome": "welcome_home",
			"cue": cue,
			"start_pos": old_pos,
			"pos": desk_pos,
			"long_absence": away_seconds >= 14400,
			"narration": greeting,
		}

	def compute_next_ambient_delay_sec(
		self,
		user_active: bool,
		presence_level: str = "normal",
	) -> float:
		"""依照存在感檔位、作息、精力與打字活躍度，決定下一次房間生活音還要等多久。"""
		phase = self.get_circadian_phase()
		base = {
			"dawn_greeting": 58.0,
			"morning_alert": 68.0,
			"afternoon_nap": 95.0,
			"evening_playful": 52.0,
			"midnight_zoomies": 42.0,
		}[phase]

		presence_mult = {
			"high": 0.55,
			"normal": 1.0,
			"low": 2.6,
		}.get(presence_level, 1.0)
		# 精力越高間隔越短；你正在忙碌打字時稍微放慢腳步不要太吵，並疊加小習慣與好動節奏
		energy_factor = 1.2 - (self.state.energy / 180.0)
		activity_factor = 1.18 if user_active else 0.88
		habit_mult = self.profile.habit_spec.ambient_delay_mult
		playful_mult = 1.06 - (self.state.playful / 500.0)
		jitter = self.rng.uniform(0.85, 1.15)
		return max(22.0, min(360.0, base * presence_mult * energy_factor * activity_factor * habit_mult * playful_mult * jitter))

	def ensure_today_diary(self) -> DailyDiary:
		"""確認小日記日期是不是今天；換新的一天就自動歸零重新記錄。"""
		today = self.date_provider()
		if self.state.diary.date != today:
			self.state.diary = DailyDiary(date=today)
		return self.state.diary

	def record_diary(self, field_name: str, delta: int = 1) -> None:
		"""把今天的互動次數記進每日小日記裡。"""
		diary = self.ensure_today_diary()
		if hasattr(diary, field_name):
			current = int(getattr(diary, field_name))
			setattr(diary, field_name, max(0, current + delta))

	def get_daily_diary_text(self) -> str:
		"""整理出一段小孩也看得懂、充滿陪伴感的今日貓咪小日記。"""
		d = self.ensure_today_diary()
		spot = self.get_current_spot_label()
		parts = [
			_("今天（{date}）是{name}陪你的第{days}天，現在牠窩在{spot}。").format(
				date=d.date,
				name=self.profile.name,
				days=self.state.companionship_days,
				spot=spot,
			),
			_("今天陪你敲了{keys}下鍵盤，被你摸摸{pets}次，吃了{meals}頓飯，照顧了{care}次。").format(
				keys=d.keystrokes,
				pets=d.pet_count,
				meals=d.meals_fed,
				care=d.care_count,
			),
			_("另外一起玩了{wand}場逗貓棒，完成{pomo}次專心番茄鐘，阻止搗蛋{stop}次！").format(
				wand=d.wand_games_played,
				pomo=d.pomodoros_done,
				stop=d.mischief_stopped,
			),
		]
		if d.app_activity:
			top_cat = max(d.app_activity.items(), key=lambda item: item[1])[0]
			activity_notes = {
				"editor": _("今天大半時間都在書桌前陪你安靜寫作或敲程式。"),
				"terminal": _("今天好常蹲在電腦散熱口旁看你跑終端機指令。"),
				"browser": _("今天跟著你在窗台逛了不少網頁看熱鬧。"),
				"files": _("今天陪你在資料夾紙箱裡翻找了好多檔案。"),
				"chat": _("今天一直窩在你腿上聽你跟朋友聊天。"),
				"media": _("今天乖乖趴在一旁陪你聽歌看影片。"),
			}
			note = activity_notes.get(top_cat)
			if note:
				parts.append(note)
		return "".join(parts)

	def get_effective_weather(self, weather_mode: str, month: Optional[int] = None) -> str:
		"""依照設定或目前月份（純本地端判斷，免連網）決定房間的季節天氣氛圍。"""
		if weather_mode in ("rainy", "cozy_winter", "sunny"):
			return weather_mode
		target_month = month
		if target_month is None:
			try:
				target_month = int(self.date_provider().split("-")[1])
			except Exception:
				target_month = datetime.date.today().month
		if target_month in (12, 1, 2):
			return "cozy_winter"
		if target_month in (3, 4, 5):
			return "rainy"
		return "sunny"

	def check_special_occasion(
		self,
		owner_birthday: str = "",
		hour: Optional[int] = None,
	) -> Optional[Dict[str, object]]:
		"""每天只檢查一次今天是不是生日、特別節日或週五小週末，觸發專屬迎接。"""
		today_str = self.date_provider()
		if self.state.last_special_event_date == today_str:
			return None
		try:
			parsed_date = datetime.date.fromisoformat(today_str)
		except ValueError:
			parsed_date = datetime.date.today()

		mm_dd = f"{parsed_date.month:02d}-{parsed_date.day:02d}"
		cur_hour = self.hour_provider() if hour is None else hour
		occasion_msg: Optional[str] = None

		if owner_birthday and mm_dd == owner_birthday:
			occasion_msg = _("生日快樂！{name}今天特別黏著你撒嬌，祝你天天開心！").format(name=self.profile.name)
		elif mm_dd == "01-01":
			occasion_msg = _("新年快樂！{name}搖著鈴鐺陪你迎接全新的一年！").format(name=self.profile.name)
		elif mm_dd == "12-25":
			occasion_msg = _("聖誕快樂！{name}蹲在暖呼呼的角落對你喵喵祝福。").format(name=self.profile.name)
		elif mm_dd == "02-14":
			occasion_msg = _("情人節快樂！{name}決定今天只當你一個人的小甜心。").format(name=self.profile.name)
		elif parsed_date.weekday() == 4 and cur_hour >= 18:
			occasion_msg = _("星期五晚上啦！{name}開心地在桌邊踩踏，祝你週末愉快！").format(name=self.profile.name)

		if occasion_msg is None:
			return None

		self.state.last_special_event_date = today_str
		self.state.mood = _clamp(self.state.mood + 15)
		self.state.affinity = _clamp(self.state.affinity + 5)
		return {
			"outcome": "special_occasion",
			"cue": "welcome_home",
			"followup_cue": "collar_bell",
			"pos": (0.2, 0.5),
			"narration": occasion_msg,
		}

	def set_emotional_state(
		self,
		mood_state: str,
		duration_sec: float = 300.0,
		now_ts: Optional[float] = None,
	) -> None:
		"""設定會延續幾分鐘的情緒狀態（賭氣、吃飽想睡、興奮、黏人），讓互動前後有連貫感。"""
		now = self.clock() if now_ts is None else now_ts
		if mood_state not in EMOTIONAL_STATE_LABELS or mood_state == "normal" or duration_sec <= 0:
			self.state.emotional_state = "normal"
			self.state.emotional_until_ts = 0.0
			return
		self.state.emotional_state = mood_state
		self.state.emotional_until_ts = now + duration_sec

	def get_emotional_state(self, now_ts: Optional[float] = None) -> str:
		"""取得目前還在持續中的情緒狀態；時間到了會自動回歸平靜。"""
		now = self.clock() if now_ts is None else now_ts
		if self.state.emotional_state == "normal":
			return "normal"
		if now >= self.state.emotional_until_ts:
			self.state.emotional_state = "normal"
			self.state.emotional_until_ts = 0.0
			return "normal"
		return self.state.emotional_state

	def get_emotional_state_label(self, now_ts: Optional[float] = None) -> str:
		"""取得目前延續情緒的白話稱呼（平靜時回傳空字串）。"""
		return EMOTIONAL_STATE_LABELS.get(self.get_emotional_state(now_ts), "")

	def get_mastered_tricks(self) -> List[str]:
		"""列出已經完全學會（熟練度 100）的才藝代號。"""
		return [tid for tid, pct in self.state.trick_mastery.items() if pct >= 100 and tid in TRICK_CATALOG]

	def handle_trick_training(self, trick_id: str, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""教貓咪學才藝，或讓已經學會的貓咪當場表演給你看！"""
		if trick_id not in TRICK_CATALOG:
			return {"outcome": "unknown", "narration": _("找不到這項才藝。")}
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.touch_companionship_day()
		self.state.last_interaction_ts = now
		spec = TRICK_CATALOG[trick_id]
		cur_pct = self.state.trick_mastery.get(trick_id, 0)
		self.record_diary("tricks_practiced", 1)

		if cur_pct >= 100:
			old_pos, lap_pos = self.move_to_spot("lap")
			self.state.mood = _clamp(self.state.mood + 8)
			self.state.affinity = _clamp(self.state.affinity + 3)
			self.set_emotional_state("excited", 300.0, now)
			return {
				"outcome": "performed_trick",
				"trick_id": trick_id,
				"cue": spec.perform_cue,
				"followup_cue": spec.followup_cue,
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _("{name}俐落地表演了「{trick}」！{desc}").format(
					name=self.profile.name,
					trick=spec.name,
					desc=spec.description,
				),
			}

		gain = 35 if self.state.mood >= 65 else 25
		new_pct = min(100, cur_pct + gain)
		self.state.trick_mastery[trick_id] = new_pct
		self.state.affinity = _clamp(self.state.affinity + 4)
		self.state.mood = _clamp(self.state.mood + 6)
		self._drift_trait("playful", 1)

		if new_pct >= 100:
			self.set_emotional_state("excited", 300.0, now)
			return {
				"outcome": "mastered_trick",
				"trick_id": trick_id,
				"mastery": new_pct,
				"cue": spec.perform_cue,
				"followup_cue": "meow_happy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("太棒了！{name}完全學會「{trick}」囉！以後心情好還會自己表演！").format(
					name=self.profile.name,
					trick=spec.name,
				),
			}

		return {
			"outcome": "practiced_trick",
			"trick_id": trick_id,
			"mastery": new_pct,
			"cue": spec.perform_cue,
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("你耐心教{name}練習「{trick}」，目前熟練度 {pct}%！").format(
				name=self.profile.name,
				trick=spec.name,
				pct=new_pct,
			),
		}

	def is_catnip_active(self, now_ts: Optional[float] = None) -> bool:
		"""檢查貓咪現在是不是正處於撒貓薄荷後的 60 秒微醺開心狀態。"""
		now = self.clock() if now_ts is None else now_ts
		return now < self.state.catnip_until_ts

	def is_sunbathing(self, weather_mode: str, hour: Optional[int] = None) -> bool:
		"""檢查現在是不是晴朗白天（09:00 到 16:00），讓貓咪跟著陽光打滾曬暖。"""
		if self.state.focus_mode or self.state.hiding:
			return False
		cur_hour = self.hour_provider() if hour is None else (hour % 24)
		return self.get_effective_weather(weather_mode) == "sunny" and (9 <= cur_hour <= 16)

	def get_current_sleep_pose(self) -> str:
		"""回傳一個可愛的真貓睡姿描述（例如縮成烤焦吐司或液態融化在紙箱裡）。"""
		if not self.state.sleep_pose or self.state.sleep_pose not in SLEEP_POSES:
			self.state.sleep_pose = self.rng.choice(SLEEP_POSES)
		return self.state.sleep_pose

	def rotate_sleep_pose(self) -> str:
		"""在打盹或換姿勢睡覺時換一個新的搞笑睡姿。"""
		self.state.sleep_pose = self.rng.choice(SLEEP_POSES)
		return self.state.sleep_pose

	def record_milestone(self, milestone_id: str) -> Optional[str]:
		"""把首次達成的重要里程碑永久記進成長回憶錄裡（每個只記一次）。"""
		if milestone_id not in MILESTONE_CATALOG:
			return None
		if any(m.get("id") == milestone_id for m in self.state.memories):
			return None
		title = MILESTONE_CATALOG[milestone_id]
		self.state.memories.append({
			"id": milestone_id,
			"date": self.date_provider(),
			"title": title,
		})
		return title

	def get_memories_text(self) -> str:
		"""把你們從領養到現在的重要回憶與里程碑念出來。"""
		if not self.state.memories:
			self.record_milestone("adopted")
		lines = [
			_("{name}陪伴你第{days}天了，你們的成長回憶錄共有{cnt}條紀錄：").format(
				name=self.profile.name,
				days=self.state.companionship_days,
				cnt=len(self.state.memories),
			)
		]
		for m in self.state.memories[-5:]:
			lines.append(_("{date}：{title}。").format(date=m["date"], title=m["title"]))
		return "".join(lines)

	def handle_give_catnip(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""每天限用一次撒貓薄荷：讓貓咪進入 60 秒微醺翻滾模式，連肚子都能隨便摸！"""
		now = self.clock() if now_ts is None else now_ts
		today = self.date_provider()
		if self.state.last_catnip_date == today:
			return {
				"outcome": "catnip_cooldown",
				"cue": "meow_lazy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("今天已經撒過貓薄荷啦，明天再讓{name}嗨一次吧！").format(name=self.profile.name),
			}

		self.state.last_catnip_date = today
		self.state.catnip_until_ts = now + 60.0
		self.state.mood = _clamp(self.state.mood + 20)
		self.state.affinity = _clamp(self.state.affinity + 5)
		self.state.jealous_active = False
		self.set_emotional_state("excited", 300.0, now)
		self.record_milestone("first_catnip")
		old_pos, lap_pos = self.move_to_spot("lap")
		return {
			"outcome": "catnip_high",
			"cue": "bag_roll",
			"followup_cue": "purr_loud",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": _("{name}聞到貓薄荷瞬間微醺倒地翻滾！接下來 1 分鐘連肚肚都隨便你摸！").format(
				name=self.profile.name,
			),
		}

	def handle_pat_butt(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""輕拍貓屁股互動：依抽到的貓咪體質，可能越拍越爽或拍幾下就抗議。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now
		self.state.jealous_active = False
		if self.state.hiding:
			return self._advance_hiding_recovery("pet")  # type: ignore[return-value]

		# 熟睡時輕拍屁股會迷糊醒來（修掉原本誤引用未定義變數 zone 的錯誤）
		if self.get_activity_mode(now) == "sleeping":
			self.wake_up(now, reason="butt_pat_wake")
			if self.profile.loves_butt_pats:
				self.state.mood = _clamp(self.state.mood + 6)
				self.state.affinity = _clamp(self.state.affinity + 3)
				self.record_diary("pet_count", 1)
				return {
					"outcome": "butt_pat_sleep_wake",
					"woke_up": True,
					"cue": "trill_greet",
					"followup_cue": "purr_soft",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("熟睡中的{name}被拍了拍屁股，迷糊「布嚕」醒來還翹起尾巴蹭你！").format(
						name=self.profile.name,
					),
				}
			return {
				"outcome": "butt_pat_sleep_wake",
				"woke_up": True,
				"cue": "meow_lazy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("熟睡中的{name}被拍醒，睡眼惺忪翻了個身瞄了你一眼。").format(
					name=self.profile.name,
				),
			}

		old_pos, lap_pos = self.move_to_spot("lap")
		self.state.butt_pat_count += 1

		if self.profile.loves_butt_pats or self.is_catnip_active(now):
			self.state.mood = _clamp(self.state.mood + 8)
			self.state.affinity = _clamp(self.state.affinity + 4)
			self.record_diary("pet_count", 1)
			return {
				"outcome": "butt_pat_happy",
				"cue": "meow_happy",
				"followup_cue": "purr_loud",
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _("啪啪！{name}最喜歡被拍屁股了，翹高尾巴大呼嚕！").format(name=self.profile.name),
			}

		if self.state.butt_pat_count <= 2:
			self.state.mood = _clamp(self.state.mood + 3)
			self.state.affinity = _clamp(self.state.affinity + 2)
			return {
				"outcome": "butt_pat_shy",
				"cue": "purr_soft",
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _("啪啪！{name}有點害羞地回頭看了你一眼。").format(name=self.profile.name),
			}

		self.state.butt_pat_count = 0
		self.state.mood = _clamp(self.state.mood - 5)
		return {
			"outcome": "butt_pat_protest",
			"cue": "tail_thump",
			"followup_cue": "meow_complain",
			"pos": lap_pos,
			"narration": _("{name}不喜歡一直被拍屁股，回頭輕拍你的手抗議！").format(name=self.profile.name),
		}

	def handle_chat(
		self,
		weather_mode: str = "auto_season",
		now_ts: Optional[float] = None,
	) -> Dict[str, object]:
		"""跟話癆貓聊兩句：依心情、傲嬌度、曬太陽或連聊次數用真貓叫頂嘴接腔。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now

		if (now - self.state.last_chat_ts) > 45.0:
			self.state.chat_streak = 0
		self.state.last_chat_ts = now
		self.state.chat_streak += 1

		was_jealous = self.state.jealous_active
		self.state.jealous_active = False
		self.state.mood = _clamp(self.state.mood + 5)
		self.state.affinity = _clamp(self.state.affinity + (4 if was_jealous else 2))

		if was_jealous:
			return {
				"outcome": "chat_soothed_jealousy",
				"cue": "nuzzle_purr",
				"followup_cue": "meow_happy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("你轉頭哄{name}兩句，牠得意地喵了一聲，終於不吃醋了。").format(
					name=self.profile.name,
				),
			}

		if self.is_catnip_active(now):
			return {
				"outcome": "chat_catnip",
				"cue": "chirp_ekekek",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}眼神迷茫地對著空氣喵嗚咪嗚胡言亂語。").format(name=self.profile.name),
			}

		if self.state.chat_streak >= 3 and self.state.tsundere >= 50:
			return {
				"outcome": "chat_sassy",
				"cue": "meow_complain",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}不耐煩地頂嘴喵了一長聲，叫你不要一直碎碎念！").format(
					name=self.profile.name,
				),
			}

		if self.is_sunbathing(weather_mode):
			return {
				"outcome": "chat_sun",
				"cue": "meow_lazy",
				"followup_cue": "purr_soft",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}正在曬太陽烤麵包，懶洋洋瞇眼嗯了一聲回你。").format(
					name=self.profile.name,
				),
			}

		style = self.get_personality_style_key()
		if self.state.mood >= 70:
			if style == "chatty":
				return self._apply_vocal_style({
					"outcome": "chat_sweet",
					"cue": "trill_greet",
					"followup_cue": "meow_happy",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}打開話匣子對你連環「布嚕喵～」，好像有講不完的小事想報告！").format(
						name=self.profile.name,
					),
				})
			if self.profile.talkative <= 38:
				return self._apply_vocal_style({
					"outcome": "chat_sweet",
					"cue": "nuzzle_purr",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}不太愛大聲叫，只安靜貼過來用溫柔呼嚕代替回答你。").format(
						name=self.profile.name,
					),
				})
			if style == "tsundere":
				return self._apply_vocal_style({
					"outcome": "chat_sweet",
					"cue": "meow_lazy",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("{name}撇過頭冷靜哼了一小聲，其實尾巴尖正輕輕晃著回應你。").format(
						name=self.profile.name,
					),
				})
			return self._apply_vocal_style({
				"outcome": "chat_sweet",
				"cue": "meow_happy",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}歪著頭甜膩地喵了一聲，像在問你今天過得怎樣！").format(
					name=self.profile.name,
				),
			})

		if style == "shy":
			return self._apply_vocal_style({
				"outcome": "chat_curious",
				"cue": "purr_soft",
				"pos": (self.state.room_x, self.state.room_y),
				"narration": _("{name}小聲地從喉嚨吐出一句輕呼嚕，害羞地看著你。").format(
					name=self.profile.name,
				),
			})

		return self._apply_vocal_style({
			"outcome": "chat_curious",
			"cue": "meow_curious",
			"pos": (self.state.room_x, self.state.room_y),
			"narration": _("{name}耳朵動了動，短促回了一聲「嗯？」。").format(name=self.profile.name),
		})

	def trigger_jealousy(self) -> Dict[str, object]:
		"""貓咪吃醋了：故意擠到你面前超大聲呼嚕跟拍尾巴刷存在感。"""
		self.state.jealous_active = True
		old_pos, lap_pos = self.move_to_spot("lap")
		return {
			"outcome": "jealous_attention",
			"cue": "jump_desk",
			"followup_cue": "tail_thump",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": _("{name}看你一直顧著打電腦不理牠，吃醋擠到你手腕前拍尾巴討摸！").format(
				name=self.profile.name,
			),
		}

	def record_habit_activity(self, category: str) -> None:
		"""根據你在電腦上常做的事情，記進今日軌跡並讓貓咪的性格悄悄往對應方向養成。"""
		diary = self.ensure_today_diary()
		diary.app_activity[category] = diary.app_activity.get(category, 0) + 1
		if category in ("editor", "terminal"):
			# 常安靜寫程式或用終端機，貓咪會慢慢養成更愛窩著陪你的黏人性格
			self._drift_trait("clingy", 1)
		elif category in ("browser", "files"):
			self._drift_trait("playful", 1)

	def is_free_belly_active(self, now_ts: Optional[float] = None) -> bool:
		"""檢查現在是否處於免費嚕肚肚獎勵特權時間內。"""
		now = self.clock() if now_ts is None else now_ts
		return now < self.state.free_belly_until_ts

	def grant_free_belly(self, duration_sec: float = 120.0, now_ts: Optional[float] = None) -> None:
		"""賞給主人一段時間可以隨便摸肚子不踢人的免費特權。"""
		now = self.clock() if now_ts is None else now_ts
		self.state.free_belly_until_ts = max(self.state.free_belly_until_ts, now + duration_sec)

	def handle_nose_boop(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""跟貓咪碰碰鼻子或親親額頭：高親密度時發出貼耳幸福呼嚕與鼻息聲。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now
		self.state.jealous_active = False
		if self.state.hiding:
			return self._advance_hiding_recovery("pet")  # type: ignore[return-value]

		# 熟睡時輕摸頭或摸背不會驚醒牠，也不消耗摸摸耐性；摸下巴或肚子才會醒來
		if self.get_activity_mode(now) == "sleeping":
			if zone in ("head", "back"):
				self.state.mood = _clamp(self.state.mood + 5)
				self.state.affinity = _clamp(self.state.affinity + 3)
				self.record_diary("pet_count", 1)
				return {
					"outcome": "sleep_pet",
					"woke_up": False,
					"zone_preference": self.profile.zone_preferences.get(zone, "like"),
					"cue": "purr_soft",
					"pos": (self.state.room_x, self.state.room_y),
					"narration": _("你輕輕摸了摸熟睡中的{name}，牠沒醒過來，只迷糊咕嚕一聲翻了個身繼續睡。").format(
						name=self.profile.name,
					),
				}
			self.wake_up(now, reason="pet_wake")

		old_pos, lap_pos = self.move_to_spot("lap")
		self.state.mood = _clamp(self.state.mood + 8)
		self.state.affinity = _clamp(self.state.affinity + 4)
		self._drift_trait("clingy", 1)
		self.record_diary("pet_count", 1)
		self.record_milestone("first_nose_boop")
		self.set_emotional_state("cozy", 300.0, now)

		if self.state.affinity >= 40:
			msg = _("啵！{name}閉著眼睛用濕濕的小鼻頭回碰你，發出幸福的「布嚕嚕～」貼耳大呼嚕。").format(
				name=self.profile.name,
			)
			return {
				"outcome": "nose_boop_sweet",
				"cue": "trill_greet",
				"followup_cue": "nose_boop",
				"start_pos": old_pos,
				"pos": (0.0, 0.12),
				"narration": msg,
			}

		msg = _("{name}有點害羞地把鼻尖湊過來輕碰了一下你的指尖，耳朵微微發熱。").format(
			name=self.profile.name,
		)
		return {
			"outcome": "nose_boop_shy",
			"cue": "nose_boop",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": msg,
		}

	def handle_whisper_message(
		self,
		message: str,
		now_ts: Optional[float] = None,
	) -> Dict[str, object]:
		"""軟萌情緒樹洞：純本地辨識主人心裡話的情緒，不評斷只給出暖心貓咪陪伴。"""
		now = self.clock() if now_ts is None else now_ts
		self.update_time_decay(now)
		self.state.last_interaction_ts = now
		self.state.jealous_active = False
		self.record_milestone("first_whisper")

		clean = (message or "").strip()
		lowered = clean.lower()

		comfort_words = (
			"累", "煩", "難過", "傷心", "想哭", "壓力", "崩潰", "辛苦",
			"沮喪", "生氣", "委屈", "低落", "好糟", "疲倦", "無力", "煩躁",
			"sad", "tired", "stress", "upset", "angry",
		)
		celebrate_words = (
			"開心", "高興", "成功", "完成", "太棒", "過關", "順利", "好耶",
			"爽", "終於", "恭喜", "爽翻", "happy", "yay", "done", "great",
		)
		affection_words = (
			"愛你", "喜歡", "可愛", "乖", "想你", "抱抱", "親親", "寶貝",
			"好想", "love", "cute", "miss",
		)
		hungry_words = ("餓", "想吃", "晚餐", "午餐", "早餐", "宵夜", "肚子叫")

		if any(word in lowered for word in comfort_words):
			old_pos, lap_pos = self.move_to_spot("lap")
			self.state.mood = _clamp(self.state.mood + 6)
			self.state.affinity = _clamp(self.state.affinity + 5)
			self.grant_free_belly(120.0, now)
			self.set_emotional_state("cozy", 300.0, now)
			return {
				"outcome": "whisper_comfort",
				"tone": "comfort",
				"cue": "nuzzle_purr",
				"followup_cue": "trill_greet",
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _(
					"{name}聽懂了你今天好辛苦，立刻跳進你懷裡用頭頂著你手心大聲呼嚕，"
					"還翻出軟肚肚給你免費隨便摸兩分鐘安慰你！"
				).format(name=self.profile.name),
			}

		if any(word in lowered for word in celebrate_words):
			old_pos, lap_pos = self.move_to_spot("lap")
			self.state.mood = _clamp(self.state.mood + 10)
			self.state.affinity = _clamp(self.state.affinity + 4)
			self.set_emotional_state("excited", 300.0, now)
			return {
				"outcome": "whisper_celebrate",
				"tone": "celebrate",
				"cue": "trill_greet",
				"followup_cue": "collar_bell",
				"start_pos": old_pos,
				"pos": lap_pos,
				"narration": _("太棒啦！{name}開心地「布嚕嚕！」繞著你轉了一圈，替超厲害的你大聲歡呼！").format(
					name=self.profile.name,
				),
			}

		if any(word in lowered for word in affection_words):
			old_pos, _lap = self.move_to_spot("lap")
			self.state.mood = _clamp(self.state.mood + 8)
			self.state.affinity = _clamp(self.state.affinity + 5)
			self.set_emotional_state("cozy", 300.0, now)
			return {
				"outcome": "whisper_affection",
				"tone": "affection",
				"cue": "trill_greet",
				"followup_cue": "nose_boop",
				"start_pos": old_pos,
				"pos": (0.0, 0.15),
				"narration": _("{name}聽了耳朵尖都羞紅起來，用力貼上你的手背蹭了又蹭：牠也最喜歡你了！").format(
					name=self.profile.name,
				),
			}

		if any(word in lowered for word in hungry_words):
			old_pos, bowl_pos = self.move_to_spot("food_bowl")
			return {
				"outcome": "whisper_hungry",
				"tone": "hungry",
				"cue": "bowl_clink",
				"followup_cue": "meow_happy",
				"start_pos": old_pos,
				"pos": bowl_pos,
				"narration": _("{name}聽到你說餓了也跟著跑去飯碗旁喵一聲：牠也覺得我們該吃點好料的了！").format(
					name=self.profile.name,
				),
			}

		pos = (self.state.room_x, self.state.room_y)
		self.state.mood = _clamp(self.state.mood + 4)
		self.state.affinity = _clamp(self.state.affinity + 3)
		return {
			"outcome": "whisper_listen",
			"tone": "listen",
			"cue": "trill_greet",
			"followup_cue": "purr_soft",
			"pos": pos,
			"narration": _("{name}歪著毛茸茸的腦袋認真聽完你說的話，溫柔地「布嚕」一聲點點頭陪著你。").format(
				name=self.profile.name,
			),
		}

	def handle_good_morning(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""早上見面的軟萌早安儀式：伸懶腰後用布嚕嚕招呼聲迎接主人。"""
		now = self.clock() if now_ts is None else now_ts
		old_pos, lap_pos = self.move_to_spot("lap")
		self.state.mood = _clamp(self.state.mood + 5)
		self.state.affinity = _clamp(self.state.affinity + 2)
		self.state.last_interaction_ts = now
		return {
			"outcome": "good_morning",
			"cue": "stretch_yawn",
			"followup_cue": "trill_greet",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": _("早安！{name}剛伸完大懶腰就「布嚕嚕！」跑到你手邊，準備今天也陪你一起度過！").format(
				name=self.profile.name,
			),
		}

	def handle_good_night(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""睡前晚安小儀式：發出踩棉被與漸柔呼嚕聲，溫柔幫主人收尾這一天。"""
		now = self.clock() if now_ts is None else now_ts
		self.state.last_goodnight_date = self.date_provider()
		self.state.last_interaction_ts = now
		old_pos, lap_pos = self.move_to_spot("lap")
		self.state.mood = _clamp(self.state.mood + 6)
		self.state.affinity = _clamp(self.state.affinity + 3)
		self.set_emotional_state("cozy", 300.0, now)
		return {
			"outcome": "good_night",
			"cue": "tuck_blanket",
			"followup_cue": "purr_soft",
			"start_pos": old_pos,
			"pos": lap_pos,
			"narration": _("晚安！{name}鑽進暖呼呼的被窩踩了兩下棉被，閉上眼睛輕輕呼嚕陪你好好休息。").format(
				name=self.profile.name,
			),
		}
