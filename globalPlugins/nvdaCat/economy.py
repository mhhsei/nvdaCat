"""白手起家金幣經濟、商店目錄、分區房間擴建與長線平衡引擎。

這個模組採用「資料驅動註冊表」設計，讓房間區域、家具擺設、配飾、設施升級與消耗品
都能透過清單輕鬆擴充，同時確保金幣產出與消耗在長線慢養節奏下保持穩定平衡，
並在讀寫存檔時完整保留未來版本的新欄位與未知商品代號。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


@dataclass(frozen=True)
class RoomZoneSpec:
	"""定義一個可解鎖擴建的房間區域，包含專屬格位、環境聲景與舒適度加成。"""

	zone_id: str
	name: str
	description: str
	price: int
	slot_ids: Tuple[str, ...]
	ambient_cue: Optional[str] = None
	comfort_bonus: int = 0
	unlock_story: str = ""
	required_zone: Optional[str] = None


ROOM_ZONE_ORDER: Tuple[str, ...] = (
	"desk_corner",
	"sunny_window",
	"cozy_living",
	"dining_nook",
	"sun_balcony",
)

ROOM_ZONES: Dict[str, RoomZoneSpec] = {
	"desk_corner": RoomZoneSpec(
		zone_id="desk_corner",
		name=_("書桌旁小角落"),
		description=_("剛收養貓咪時唯一的小基地，就在書桌旁與桌下共 2 個位置。"),
		price=0,
		slot_ids=("desk_side", "under_desk"),
		ambient_cue=None,
		comfort_bonus=0,
		unlock_story=_("書桌旁的小角落已經準備好，等著你們一起把家慢慢變大。"),
		required_zone=None,
	),
	"sunny_window": RoomZoneSpec(
		zone_id="sunny_window",
		name=_("陽光窗台區"),
		description=_("打通面向窗戶的明亮窗台與窗角，新增 2 個觀景格位與窗外鳥鳴聲景。"),
		price=1500,
		slot_ids=("front_window", "window_corner"),
		ambient_cue="chirp_ekekek",
		comfort_bonus=8,
		unlock_story=_("陽光窗台區擴建完成！溫暖的日照灑進來，貓咪馬上跳上去看窗外風景。"),
		required_zone="desk_corner",
	),
	"cozy_living": RoomZoneSpec(
		zone_id="cozy_living",
		name=_("溫馨客廳區"),
		description=_("把書桌前方拓寬成能奔跑翻滾的客廳地板與牆角，一次新增 3 個大空間格位！"),
		price=3500,
		slot_ids=("left_wall", "center_floor", "right_wall"),
		ambient_cue="paw_dash",
		comfort_bonus=12,
		unlock_story=_("溫馨客廳區完工囉！地板變得好寬敞，貓咪在房間裡開心衝刺一圈！"),
		required_zone="sunny_window",
	),
	"dining_nook": RoomZoneSpec(
		zone_id="dining_nook",
		name=_("專屬飲食茶水間"),
		description=_("規劃出左後與右後的安靜飲食及休息角，新增 2 個格位與柔和泉水氛圍。"),
		price=6500,
		slot_ids=("back_left", "back_right"),
		ambient_cue="fountain_water",
		comfort_bonus=10,
		unlock_story=_("專屬飲食茶水間開張了！吃飯喝水跟睡覺的動線變得更舒服順暢。"),
		required_zone="cozy_living",
	),
	"sun_balcony": RoomZoneSpec(
		zone_id="sun_balcony",
		name=_("療癒陽光小陽台"),
		description=_("推開玻璃門來到微風吹拂的室內小陽台，新增 3 個景觀與曬太陽專屬格位！"),
		price=11000,
		slot_ids=("balcony_left", "balcony_rail", "balcony_mat"),
		ambient_cue="soft_rain",
		comfort_bonus=15,
		unlock_story=_("療癒陽光小陽台落成！微風與陽光讓這座貓咪小宅變得像度假天堂。"),
		required_zone="dining_nook",
	),
}


# 聲學裝飾商店屬性表：(金幣價格, 擺放舒適度加成, 前置需求區域或 None)
# 價格依長線慢養設計，開局免費贈送的破舊小紙箱價格為 0 且不重複販售
DECOR_SHOP_META: Dict[str, Tuple[int, int, Optional[str]]] = {
	"starter_box": (0, 2, None),
	"mini_sisal_mat": (180, 4, None),
	"bell_ball_track": (240, 5, None),
	"yarn_basket": (360, 6, None),
	"brass_wind_chime": (420, 7, "sunny_window"),
	"plush_blanket_nest": (480, 8, None),
	"cardboard_castle": (560, 8, None),
	"catnip_planter": (650, 9, "sunny_window"),
	"window_hammock": (720, 10, "sunny_window"),
	"crinkle_tunnel": (880, 10, "cozy_living"),
	"sisal_cat_tree": (1200, 12, "cozy_living"),
	"ceramic_water_fountain": (1350, 12, "dining_nook"),
	"heated_cushion": (1450, 13, "cozy_living"),
	"wooden_scratch_lounge": (1650, 14, "cozy_living"),
	"bamboo_balcony_mat": (1900, 14, "sun_balcony"),
	"balcony_bird_feeder": (2400, 16, "sun_balcony"),
}

# 商店販售的可愛聽覺配飾價格表
ACCESSORY_SHOP_PRICES: Dict[str, int] = {
	"velvet_bow": 220,
	"silver_bell": 320,
	"wood_charm": 420,
}

# 舊版「房間玩具箱」物品與統一後的「主房間聲學裝飾」對應表，確保舊存檔已買物品無損繼承
LEGACY_TOY_TO_DECOR: Dict[str, str] = {
	"bell_ball": "bell_ball_track",
	"cardboard_maze": "cardboard_castle",
	"water_fountain": "ceramic_water_fountain",
	"warm_blanket": "plush_blanket_nest",
}

# 各房間擴建階段對應的 3D 空間殘響尺度（小角落緊湊、大客廳與陽台開闊）
ZONE_ACOUSTIC_SCALES: Tuple[float, ...] = (0.72, 0.88, 1.05, 1.20, 1.35)


@dataclass(frozen=True)
class FacilityTierSpec:
	"""定義居家設施升級的單一階級效果、價格與舒適度加成。"""

	tier: int
	name: str
	description: str
	price: int
	decay_factor: float
	comfort_bonus: int


@dataclass(frozen=True)
class FacilitySpec:
	"""定義可永久升級的日常照顧設施（飯碗、水碗、貓砂盆）。"""

	facility_id: str
	base_name: str
	tiers: Tuple[FacilityTierSpec, ...]


FACILITY_CATALOG: Dict[str, FacilitySpec] = {
	"bowl": FacilitySpec(
		facility_id="bowl",
		base_name=_("飯碗設備"),
		tiers=(
			FacilityTierSpec(
				tier=1,
				name=_("陶瓷護頸斜口碗"),
				description=_("吃飯更順口不沾鬍鬚，飢餓消化速度減緩 18%，舒適度 +4。"),
				price=600,
				decay_factor=0.82,
				comfort_bonus=4,
			),
			FacilityTierSpec(
				tier=2,
				name=_("自動定時保鮮餵食器"),
				description=_("少量多餐保持乾乾香脆，飢餓消化速度減緩 35%，舒適度 +8。"),
				price=1500,
				decay_factor=0.65,
				comfort_bonus=8,
			),
		),
	),
	"water": FacilitySpec(
		facility_id="water",
		base_name=_("飲水設備"),
		tiers=(
			FacilityTierSpec(
				tier=1,
				name=_("靜音過濾循環水碗"),
				description=_("減少水碗自然蒸發 30%，水質更清甜，舒適度 +5。"),
				price=700,
				decay_factor=0.70,
				comfort_bonus=5,
			),
			FacilityTierSpec(
				tier=2,
				name=_("頂級恆溫活水飲水機"),
				description=_("大幅減少蒸發 60% 並維持恆溫流動，舒適度 +9。"),
				price=1650,
				decay_factor=0.40,
				comfort_bonus=9,
			),
		),
	),
	"litter": FacilitySpec(
		facility_id="litter",
		base_name=_("貓砂設備"),
		tiers=(
			FacilityTierSpec(
				tier=1,
				name=_("加高防噴雙層貓砂盆"),
				description=_("貓砂變髒速度減緩 25%，腳腳更乾淨，舒適度 +5。"),
				price=800,
				decay_factor=0.75,
				comfort_bonus=5,
			),
			FacilityTierSpec(
				tier=2,
				name=_("靜音除臭智慧貓砂屋"),
				description=_("自動掩埋除臭，變髒速度減緩 50%，舒適度 +10。"),
				price=1800,
				decay_factor=0.50,
				comfort_bonus=10,
			),
		),
	),
}


@dataclass(frozen=True)
class ConsumableSpec:
	"""定義商店販售的非強制性樂趣消耗品（零食、罐頭、貓草、替換抓板）。"""

	item_id: str
	name: str
	description: str
	price: int
	cue: str
	followup_cue: Optional[str] = None


CONSUMABLE_CATALOG: Dict[str, ConsumableSpec] = {
	"freeze_dried_snack": ConsumableSpec(
		item_id="freeze_dried_snack",
		name=_("手工雞肉凍乾"),
		description=_("酥脆小零食：隨時安撫傲嬌或哄回冷戰，+15 心情、+10 飽足、+2 親密。"),
		price=50,
		cue="treat_bag",
		followup_cue="eat_crunch",
	),
	"premium_tuna_can": ConsumableSpec(
		item_id="premium_tuna_can",
		name=_("頂級鮪魚主食罐頭"),
		description=_("香噴噴大餐：飽足直衝 100、+22 心情、+3 親密並進入滿足慵懶狀態。"),
		price=90,
		cue="bowl_clink",
		followup_cue="purr_loud",
	),
	"fresh_catnip_pack": ConsumableSpec(
		item_id="fresh_catnip_pack",
		name=_("特級新鮮貓草包"),
		description=_("無視每日冷卻，立刻讓貓咪進入 3 分鐘微醺並隨便摸肚肚！"),
		price=120,
		cue="bag_roll",
		followup_cue="belly_flop",
	),
	"scratcher_refill": ConsumableSpec(
		item_id="scratcher_refill",
		name=_("替換清脆瓦楞貓抓板"),
		description=_("立刻換新抓板讓磨損歸零，貓咪開心大抓特抓並 +14 心情。"),
		price=160,
		cue="scratch_post",
		followup_cue="trill_greet",
	),
}


_KNOWN_ECONOMY_FIELDS = frozenset({
	"coins",
	"total_coins_earned",
	"total_coins_spent",
	"unlocked_zones",
	"owned_decors",
	"owned_accessories",
	"facility_levels",
	"consumables",
	"daily_date",
	"daily_typing_coins",
	"daily_pomodoro_count",
	"daily_online_coins",
	"daily_offline_coins",
	"daily_care_coins",
	"daily_care_flags",
	"typing_key_buffer",
	"online_seconds_buffer",
	"last_companion_ts",
})


@dataclass
class EconomyState:
	"""持久化保存玩家的金幣、已擴建房間、所有買斷商品與每日產出統計。"""

	coins: int = 0
	total_coins_earned: int = 0
	total_coins_spent: int = 0
	unlocked_zones: List[str] = field(default_factory=lambda: ["desk_corner"])
	owned_decors: List[str] = field(default_factory=lambda: ["starter_box"])
	owned_accessories: List[str] = field(default_factory=list)
	facility_levels: Dict[str, int] = field(
		default_factory=lambda: {"bowl": 0, "water": 0, "litter": 0},
	)
	consumables: Dict[str, int] = field(default_factory=dict)
	daily_date: str = ""
	daily_typing_coins: int = 0
	daily_pomodoro_count: int = 0
	daily_online_coins: int = 0
	daily_offline_coins: int = 0
	daily_care_coins: int = 0
	daily_care_flags: List[str] = field(default_factory=list)
	typing_key_buffer: int = 0
	online_seconds_buffer: float = 0.0
	last_companion_ts: float = 0.0
	extra_fields: Dict[str, Any] = field(default_factory=dict)

	def to_dict(self) -> Dict[str, Any]:
		"""轉成 JSON 存檔字典，並把未來版本可能寫入的未知欄位原封不動保留下來。"""
		payload: Dict[str, Any] = dict(self.extra_fields)
		payload.update({
			"coins": max(0, int(self.coins)),
			"total_coins_earned": max(0, int(self.total_coins_earned)),
			"total_coins_spent": max(0, int(self.total_coins_spent)),
			"unlocked_zones": list(self.unlocked_zones),
			"owned_decors": list(self.owned_decors),
			"owned_accessories": list(self.owned_accessories),
			"facility_levels": {str(k): max(0, int(v)) for k, v in self.facility_levels.items()},
			"consumables": {str(k): max(0, int(v)) for k, v in self.consumables.items() if int(v) > 0},
			"daily_date": str(self.daily_date or ""),
			"daily_typing_coins": max(0, int(self.daily_typing_coins)),
			"daily_pomodoro_count": max(0, int(self.daily_pomodoro_count)),
			"daily_online_coins": max(0, int(self.daily_online_coins)),
			"daily_offline_coins": max(0, int(self.daily_offline_coins)),
			"daily_care_coins": max(0, int(self.daily_care_coins)),
			"daily_care_flags": list(self.daily_care_flags),
			"typing_key_buffer": max(0, int(self.typing_key_buffer)),
			"online_seconds_buffer": max(0.0, float(self.online_seconds_buffer)),
			"last_companion_ts": max(0.0, float(self.last_companion_ts)),
		})
		return payload

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "EconomyState":
		"""從 JSON 存檔安全還原經濟狀態；絕不刪減未知區域、商品或未來欄位。"""
		if not isinstance(data, dict):
			return cls()

		def _dedup_str_list(raw: object, ensure: Sequence[str] = ()) -> List[str]:
			out: List[str] = []
			if isinstance(raw, list):
				for item in raw:
					s = str(item)
					if s and s not in out:
						out.append(s)
			for req in ensure:
				if req not in out:
					out.insert(0, req)
			return out

		raw_fac = data.get("facility_levels")
		fac_levels: Dict[str, int] = {"bowl": 0, "water": 0, "litter": 0}
		if isinstance(raw_fac, dict):
			for k, v in raw_fac.items():
				try:
					fac_levels[str(k)] = max(0, int(v))
				except (TypeError, ValueError):
					pass

		raw_cons = data.get("consumables")
		consumables: Dict[str, int] = {}
		if isinstance(raw_cons, dict):
			for k, v in raw_cons.items():
				try:
					qty = max(0, int(v))
					if qty > 0:
						consumables[str(k)] = qty
				except (TypeError, ValueError):
					pass

		extra_fields = {
			str(k): v for k, v in data.items()
			if str(k) not in _KNOWN_ECONOMY_FIELDS
		}

		def _safe_int(key: str, default: int = 0) -> int:
			try:
				return max(0, int(data.get(key, default) or 0))
			except (TypeError, ValueError):
				return default

		def _safe_float(key: str, default: float = 0.0) -> float:
			try:
				return max(0.0, float(data.get(key, default) or 0.0))
			except (TypeError, ValueError):
				return default

		owned_decors = _dedup_str_list(data.get("owned_decors"), ensure=("starter_box",))
		# 舊版存檔若已有商店買過的玩具箱物品，自動無損轉換成統一的聲學裝飾
		raw_legacy_toys = data.get("owned_toys")
		if isinstance(raw_legacy_toys, list):
			for old_toy in raw_legacy_toys:
				mapped = LEGACY_TOY_TO_DECOR.get(str(old_toy))
				if mapped and mapped not in owned_decors:
					owned_decors.append(mapped)

		return cls(
			coins=_safe_int("coins", 0),
			total_coins_earned=_safe_int("total_coins_earned", 0),
			total_coins_spent=_safe_int("total_coins_spent", 0),
			unlocked_zones=_dedup_str_list(data.get("unlocked_zones"), ensure=("desk_corner",)),
			owned_decors=owned_decors,
			owned_accessories=_dedup_str_list(data.get("owned_accessories")),
			facility_levels=fac_levels,
			consumables=consumables,
			daily_date=str(data.get("daily_date") or ""),
			daily_typing_coins=_safe_int("daily_typing_coins", 0),
			daily_pomodoro_count=_safe_int("daily_pomodoro_count", 0),
			daily_online_coins=_safe_int("daily_online_coins", 0),
			daily_offline_coins=_safe_int("daily_offline_coins", 0),
			daily_care_coins=_safe_int("daily_care_coins", 0),
			daily_care_flags=_dedup_str_list(data.get("daily_care_flags")),
			typing_key_buffer=_safe_int("typing_key_buffer", 0),
			online_seconds_buffer=_safe_float("online_seconds_buffer", 0.0),
			last_companion_ts=_safe_float("last_companion_ts", 0.0),
			extra_fields=extra_fields,
		)


class EconomyEngine:
	"""掌握工作與陪伴雙軌平衡的長線金幣經濟與商店交易核心。"""

	DAILY_TYPING_CAP = 90
	DAILY_POMODORO_FULL_COUNT = 3
	POMODORO_REWARD = 30
	POMODORO_OVER_CAP_REWARD = 5
	KEYS_PER_PAYOUT = 60

	ONLINE_INTERVAL_SEC = 600.0
	ONLINE_BASE_COINS = 4
	DAILY_ONLINE_CAP = 90

	OFFLINE_THRESHOLD_SEC = 900.0
	OFFLINE_UNIT_SEC = 1800.0
	DAILY_OFFLINE_CAP = 24

	DAILY_CARE_CAP = 25

	def __init__(self, state: Optional[EconomyState] = None):
		self.state = state or EconomyState()
		self._last_vk_code: Optional[int] = None
		self._same_vk_streak: int = 0

	def ensure_daily_reset(self, today: str) -> None:
		"""跨日自動重置每日金幣上限與旗標，絕不影響餘額與已購資產。"""
		if not today:
			return
		if self.state.daily_date != today:
			self.state.daily_date = today
			self.state.daily_typing_coins = 0
			self.state.daily_pomodoro_count = 0
			self.state.daily_online_coins = 0
			self.state.daily_offline_coins = 0
			self.state.daily_care_coins = 0
			self.state.daily_care_flags = []

	def _credit(self, amount: int) -> int:
		"""安全入帳正整數金幣並同步更新累計獲得數。"""
		gained = max(0, int(amount))
		if gained <= 0:
			return 0
		self.state.coins += gained
		self.state.total_coins_earned += gained
		return gained

	def _spend(self, amount: int) -> bool:
		"""原子檢查並扣除金幣，餘額不足時回傳 False。"""
		cost = max(0, int(amount))
		if self.state.coins < cost:
			return False
		self.state.coins -= cost
		self.state.total_coins_spent += cost
		return True

	def record_typing_key(self, vk_code: int, today: str, is_non_typing: bool = False) -> int:
		"""記錄真實有效打字並依分段遞減軟上限發放金幣，防止導覽鍵或按住同鍵洗錢。"""
		self.ensure_daily_reset(today)
		if is_non_typing:
			return 0

		if vk_code == self._last_vk_code:
			self._same_vk_streak += 1
		else:
			self._last_vk_code = vk_code
			self._same_vk_streak = 1

		# 同一顆按鍵連續按超過 4 下視為連點或長按重複觸發，不計入賺錢
		if self._same_vk_streak > 4:
			return 0

		if self.state.daily_typing_coins >= self.DAILY_TYPING_CAP:
			return 0

		self.state.typing_key_buffer += 1
		if self.state.typing_key_buffer < self.KEYS_PER_PAYOUT:
			return 0

		self.state.typing_key_buffer -= self.KEYS_PER_PAYOUT
		earned_so_far = self.state.daily_typing_coins
		if earned_so_far < 40:
			raw_payout = 4
		elif earned_so_far < 70:
			raw_payout = 2
		else:
			raw_payout = 1

		room_left = max(0, self.DAILY_TYPING_CAP - earned_so_far)
		payout = min(raw_payout, room_left)
		if payout <= 0:
			return 0
		self.state.daily_typing_coins += payout
		return self._credit(payout)

	def reward_pomodoro(self, today: str) -> int:
		"""完成 25 分鐘陪工番茄鐘時發放工作獎金，每天前 3 次給滿 30 金幣。"""
		self.ensure_daily_reset(today)
		self.state.daily_pomodoro_count += 1
		if self.state.daily_pomodoro_count <= self.DAILY_POMODORO_FULL_COUNT:
			return self._credit(self.POMODORO_REWARD)
		return self._credit(self.POMODORO_OVER_CAP_REWARD)

	def tick_companion_time(
		self,
		now_ts: float,
		today: str,
		mood: int,
		placed_decor_ids: Sequence[str] = (),
	) -> int:
		"""依據在線或離線經過時間結算養貓陪伴金幣，心情與房間舒適度會適度加成。"""
		self.ensure_daily_reset(today)
		if self.state.last_companion_ts <= 0.0:
			self.state.last_companion_ts = now_ts
			return 0
		delta = now_ts - self.state.last_companion_ts
		if delta <= 0.0:
			return 0
		self.state.last_companion_ts = now_ts

		gained_total = 0
		if delta > self.OFFLINE_THRESHOLD_SEC:
			# 超過 15 分鐘視為離開電腦或關機後的離線陪伴，單次與每日皆設上限
			offline_left = max(0, self.DAILY_OFFLINE_CAP - self.state.daily_offline_coins)
			raw_offline = int(delta // self.OFFLINE_UNIT_SEC)
			payout = min(raw_offline, offline_left, self.DAILY_OFFLINE_CAP)
			if payout > 0:
				self.state.daily_offline_coins += payout
				gained_total += self._credit(payout)
			return gained_total

		# 在線陪伴：累積滿 10 分鐘結算一次，依貓咪心情與房間舒適度提供最高 1.35x 倍率
		self.state.online_seconds_buffer += delta
		while self.state.online_seconds_buffer >= self.ONLINE_INTERVAL_SEC:
			self.state.online_seconds_buffer -= self.ONLINE_INTERVAL_SEC
			online_left = max(0, self.DAILY_ONLINE_CAP - self.state.daily_online_coins)
			if online_left <= 0:
				continue
			comfort = self.calculate_comfort_score(placed_decor_ids)
			mult = 1.0
			if mood >= 70:
				mult += 0.10
			mult += 0.05 * min(5, comfort // 25)
			mult = min(1.35, mult)
			raw_online = max(1, int(round(self.ONLINE_BASE_COINS * mult)))
			payout = min(raw_online, online_left)
			self.state.daily_online_coins += payout
			gained_total += self._credit(payout)
		return gained_total

	def reward_daily_care(self, action_key: str, today: str, amount: int) -> int:
		"""發放每日首次餵食、清砂梳毛或玩小遊戲的鼓勵金幣（每日合計上限 25）。"""
		self.ensure_daily_reset(today)
		if action_key in self.state.daily_care_flags:
			return 0
		care_left = max(0, self.DAILY_CARE_CAP - self.state.daily_care_coins)
		if care_left <= 0:
			return 0
		payout = min(max(0, int(amount)), care_left)
		if payout <= 0:
			return 0
		self.state.daily_care_flags.append(action_key)
		self.state.daily_care_coins += payout
		return self._credit(payout)

	def calculate_comfort_score(self, placed_decor_ids: Iterable[str] = ()) -> int:
		"""統計目前已擴建區域、實際擺出來的裝飾與居家設施升級的總舒適度。"""
		score = 0
		for zid in self.state.unlocked_zones:
			z_spec = ROOM_ZONES.get(zid)
			if z_spec is not None:
				score += z_spec.comfort_bonus

		seen_decors = set()
		for did in placed_decor_ids:
			if not did or did in seen_decors:
				continue
			seen_decors.add(did)
			meta = DECOR_SHOP_META.get(did)
			if meta is not None:
				score += meta[1]

		for fid, spec in FACILITY_CATALOG.items():
			lvl = self.get_facility_level(fid)
			if lvl > 0:
				idx = min(lvl, len(spec.tiers)) - 1
				score += spec.tiers[idx].comfort_bonus
		return score

	def get_facility_level(self, facility_id: str) -> int:
		"""取得指定居家設施目前的升級階級（0 為陽春基本款）。"""
		return max(0, int(self.state.facility_levels.get(facility_id, 0)))

	def get_facility_decay_factor(self, facility_id: str) -> float:
		"""取得設施帶來的真實消耗減緩倍率（例如 0.65 代表消耗變為原本的 65%）。"""
		spec = FACILITY_CATALOG.get(facility_id)
		lvl = self.get_facility_level(facility_id)
		if spec is None or lvl <= 0:
			return 1.0
		idx = min(lvl, len(spec.tiers)) - 1
		return spec.tiers[idx].decay_factor

	def get_room_acoustic_scale(self) -> float:
		"""依目前已擴建區域數算出 3D 房間殘響空間尺度，讓房間變大能直接聽得出來。"""
		unlocked_cnt = len([z for z in ROOM_ZONE_ORDER if z in self.state.unlocked_zones])
		idx = max(0, min(unlocked_cnt - 1, len(ZONE_ACOUSTIC_SCALES) - 1))
		return ZONE_ACOUSTIC_SCALES[idx]

	def is_zone_unlocked(self, zone_id: str) -> bool:
		"""檢查指定房間區域是否已經擴建完成。"""
		return zone_id in self.state.unlocked_zones

	def get_unlocked_slot_ids(self) -> List[str]:
		"""依區域順序回傳目前所有已解鎖且可擺放裝飾的格位代號。"""
		slots: List[str] = []
		for zid in ROOM_ZONE_ORDER:
			if zid in self.state.unlocked_zones:
				slots.extend(ROOM_ZONES[zid].slot_ids)
		return slots

	def get_slot_zone_id(self, slot_id: str) -> Optional[str]:
		"""反查某個裝飾格位屬於哪一個房間區域。"""
		for zid, z_spec in ROOM_ZONES.items():
			if slot_id in z_spec.slot_ids:
				return zid
		return None

	def get_next_locked_zone(self) -> Optional[RoomZoneSpec]:
		"""找出下一個尚未解鎖且前置條件已達成的房間擴建區。"""
		for zid in ROOM_ZONE_ORDER:
			if zid in self.state.unlocked_zones:
				continue
			z_spec = ROOM_ZONES[zid]
			if z_spec.required_zone is None or z_spec.required_zone in self.state.unlocked_zones:
				return z_spec
		return None

	def purchase_zone(self, zone_id: str) -> Dict[str, Any]:
		"""花費金幣擴建新的相連房間區域。"""
		spec = ROOM_ZONES.get(zone_id)
		if spec is None:
			return {"ok": False, "reason": "unknown"}
		if zone_id in self.state.unlocked_zones:
			return {"ok": False, "reason": "already_unlocked", "spec": spec}
		if spec.required_zone and spec.required_zone not in self.state.unlocked_zones:
			req_spec = ROOM_ZONES.get(spec.required_zone)
			req_name = req_spec.name if req_spec else spec.required_zone
			return {"ok": False, "reason": "missing_prerequisite", "required_name": req_name, "spec": spec}
		if not self._spend(spec.price):
			return {
				"ok": False,
				"reason": "insufficient_coins",
				"needed": spec.price - self.state.coins,
				"price": spec.price,
				"spec": spec,
			}
		self.state.unlocked_zones.append(zone_id)
		return {"ok": True, "reason": "purchased", "spent": spec.price, "spec": spec}

	def purchase_decor(self, decor_id: str) -> Dict[str, Any]:
		"""在商店永久買斷一件聲學家具或裝飾品。"""
		meta = DECOR_SHOP_META.get(decor_id)
		if meta is None:
			return {"ok": False, "reason": "unknown"}
		price, comfort, req_zone = meta
		if decor_id in self.state.owned_decors:
			return {"ok": False, "reason": "already_owned"}
		if req_zone and req_zone not in self.state.unlocked_zones:
			req_spec = ROOM_ZONES.get(req_zone)
			return {
				"ok": False,
				"reason": "zone_locked",
				"required_zone": req_zone,
				"required_name": req_spec.name if req_spec else req_zone,
			}
		if not self._spend(price):
			return {
				"ok": False,
				"reason": "insufficient_coins",
				"needed": price - self.state.coins,
				"price": price,
			}
		self.state.owned_decors.append(decor_id)
		return {"ok": True, "reason": "purchased", "spent": price, "comfort": comfort}

	def purchase_accessory(self, acc_id: str) -> Dict[str, Any]:
		"""在商店買斷一款聽得見的貓咪可愛配飾。"""
		if acc_id not in ACCESSORY_SHOP_PRICES:
			return {"ok": False, "reason": "unknown"}
		if acc_id in self.state.owned_accessories:
			return {"ok": False, "reason": "already_owned"}
		price = ACCESSORY_SHOP_PRICES[acc_id]
		if not self._spend(price):
			return {
				"ok": False,
				"reason": "insufficient_coins",
				"needed": price - self.state.coins,
				"price": price,
			}
		self.state.owned_accessories.append(acc_id)
		return {"ok": True, "reason": "purchased", "spent": price}

	def upgrade_facility(self, facility_id: str) -> Dict[str, Any]:
		"""將飯碗、水碗或貓砂盆永久升級到下一階級。"""
		spec = FACILITY_CATALOG.get(facility_id)
		if spec is None:
			return {"ok": False, "reason": "unknown"}
		cur_lvl = self.get_facility_level(facility_id)
		if cur_lvl >= len(spec.tiers):
			return {"ok": False, "reason": "max_level", "spec": spec}
		next_tier = spec.tiers[cur_lvl]
		if not self._spend(next_tier.price):
			return {
				"ok": False,
				"reason": "insufficient_coins",
				"needed": next_tier.price - self.state.coins,
				"price": next_tier.price,
				"tier": next_tier,
			}
		self.state.facility_levels[facility_id] = next_tier.tier
		return {"ok": True, "reason": "upgraded", "spent": next_tier.price, "tier": next_tier, "spec": spec}

	def purchase_consumable(self, item_id: str, qty: int = 1) -> Dict[str, Any]:
		"""購買一份可囤貨使用的美味消耗品或替換貓抓板。"""
		spec = CONSUMABLE_CATALOG.get(item_id)
		count = max(1, int(qty))
		if spec is None:
			return {"ok": False, "reason": "unknown"}
		total_price = spec.price * count
		if not self._spend(total_price):
			return {
				"ok": False,
				"reason": "insufficient_coins",
				"needed": total_price - self.state.coins,
				"price": total_price,
				"spec": spec,
			}
		self.state.consumables[item_id] = self.state.consumables.get(item_id, 0) + count
		return {
			"ok": True,
			"reason": "purchased",
			"spent": total_price,
			"qty": self.state.consumables[item_id],
			"spec": spec,
		}

	def consume_item(self, item_id: str) -> Dict[str, Any]:
		"""使用 1 份庫存消耗品並扣除庫存數量。"""
		spec = CONSUMABLE_CATALOG.get(item_id)
		if spec is None:
			return {"ok": False, "reason": "unknown"}
		cur_qty = self.state.consumables.get(item_id, 0)
		if cur_qty <= 0:
			return {"ok": False, "reason": "out_of_stock", "spec": spec}
		if cur_qty == 1:
			self.state.consumables.pop(item_id, None)
		else:
			self.state.consumables[item_id] = cur_qty - 1
		return {
			"ok": True,
			"reason": "consumed",
			"remaining": self.state.consumables.get(item_id, 0),
			"spec": spec,
		}
