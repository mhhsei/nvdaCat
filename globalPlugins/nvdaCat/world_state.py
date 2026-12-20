"""完整房間世界與物理因果引擎：實現「貓就住在這裡，這裡是一個完整的世界」。

這個模組負責管理房間裡不會憑空消失的真實環境狀態與連續因果：
1. 實體物件狀態：飯碗裡的乾乾剩餘量、水碗水位、鈴鐺球目前滾到房間哪裡、桌邊杯子有沒有被推倒還沒扶起來、貓抓板的磨損程度。
2. 屋內外日照與生態：隨系統時間與天氣推移陽光照射的角落（早上窗台、中午書桌右側、傍晚紙箱旁），以及窗外晨鳥、雨聲、夜風聲景。
3. 連續體感因果：剛在日光浴角落睡過回來毛會暖烘烘；剛在冷風或雨天靠窗站著回來，摸起來毛梢會有點微涼。
4. 貓咪自主生活決策：就算你都沒按鍵，牠也會依飢餓、乾渴、太陽光斑、球的位置與好奇心自己去吃飯、喝水、追光、撥球或守在窗邊。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .cat_profile import (
	DECOR_CATALOG,
	DEFAULT_PLACED_DECORS,
	DEFAULT_UNLOCKED_DECORS,
	ROOM_DECOR_SCAN_ORDER,
	ROOM_DECOR_SLOTS,
	ROOM_SPOTS,
	SPOT_ACOUSTICS,
)

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 貓咪毛皮體感溫度代號與白話提示
FUR_TEMP_LABELS: Dict[str, str] = {
	"warm": "",
	"sun_baked": _("（毛曬得暖烘烘的，聞起來有太陽味！）"),
	"cool_breeze": _("（剛吹過窗台微風，毛梢帶著一點點涼意。）"),
	"vent_warm": _("（剛趴在電腦散熱口取暖，毛摸起來暖呼呼的！）"),
}

# 窗外隨時間與天氣變化的真實環境聲景名稱
OUTSIDE_SCENE_LABELS: Dict[str, str] = {
	"morning_birds": _("清晨窗外有小鳥在枝頭吱吱喳喳"),
	"sunbeam_quiet": _("暖洋洋的陽光正斜斜灑進房間"),
	"rain_window": _("窗外正飄著淅瀝瀝的細雨"),
	"dusk_breeze": _("黃昏的柔和光線穿過微風照在紙箱邊"),
	"night_still": _("夜深了，窗外安靜地只剩微風吹過"),
}

# 鈴鐺球可以被貓咪在房間裡撥來撥去停留的實體位置
BALL_PLAY_SPOTS: Tuple[str, ...] = (
	"desk_left",
	"desk_right",
	"cardboard_box",
	"window_sill",
	"scratch_post",
)


def _clamp_pct(value: int) -> int:
	"""將百分比類型的世界物件數值安全限制在 0 到 100 之間。"""
	return max(0, min(100, int(value)))


_KNOWN_WORLD_FIELDS = frozenset({
	"food_bowl_level",
	"water_bowl_level",
	"bell_ball_spot",
	"desk_cup_knocked",
	"scratcher_wear",
	"cat_fur_temp",
	"fur_temp_until_ts",
	"sunlight_spot",
	"outside_scene",
	"last_world_update_ts",
	"last_cat_action_summary",
	"pc_heat_warm",
	"recycle_bin_count",
	"last_app_territory",
	"user_room_id",
	"cat_room_id",
	"visit_until_ts",
	"visit_cooldown_until_ts",
	"placed_decor",
	"unlocked_decor",
})


@dataclass
class RoomWorldState:
	"""持久化保存這個立體房間裡所有實體物件、陽光與體感的連續狀態。"""

	food_bowl_level: int = 80
	water_bowl_level: int = 85
	bell_ball_spot: str = "desk_left"
	desk_cup_knocked: bool = False
	scratcher_wear: int = 10
	cat_fur_temp: str = "warm"
	fur_temp_until_ts: float = 0.0
	sunlight_spot: Optional[str] = None
	outside_scene: str = "sunbeam_quiet"
	last_world_update_ts: float = 0.0
	last_cat_action_summary: str = ""
	pc_heat_warm: bool = False
	recycle_bin_count: int = 0
	last_app_territory: str = "desk_right"
	user_room_id: str = "desktop_home"
	cat_room_id: str = "desktop_home"
	visit_until_ts: float = 0.0
	visit_cooldown_until_ts: float = 0.0
	placed_decor: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PLACED_DECORS))
	unlocked_decor: List[str] = field(default_factory=lambda: list(DEFAULT_UNLOCKED_DECORS))
	extra_fields: Dict[str, Any] = field(default_factory=dict)

	def to_dict(self) -> Dict[str, Any]:
		"""整理成可以寫入 JSON 存檔的字典結構，並保留未來擴充欄位。"""
		payload: Dict[str, Any] = dict(self.extra_fields)
		payload.update({
			"food_bowl_level": _clamp_pct(self.food_bowl_level),
			"water_bowl_level": _clamp_pct(self.water_bowl_level),
			"bell_ball_spot": self.bell_ball_spot,
			"desk_cup_knocked": bool(self.desk_cup_knocked),
			"scratcher_wear": _clamp_pct(self.scratcher_wear),
			"cat_fur_temp": self.cat_fur_temp,
			"fur_temp_until_ts": self.fur_temp_until_ts,
			"sunlight_spot": self.sunlight_spot,
			"outside_scene": self.outside_scene,
			"last_world_update_ts": self.last_world_update_ts,
			"last_cat_action_summary": self.last_cat_action_summary,
			"pc_heat_warm": bool(self.pc_heat_warm),
			"recycle_bin_count": max(0, int(self.recycle_bin_count)),
			"last_app_territory": self.last_app_territory,
			"user_room_id": self.user_room_id,
			"cat_room_id": self.cat_room_id,
			"visit_until_ts": self.visit_until_ts,
			"visit_cooldown_until_ts": self.visit_cooldown_until_ts,
			"placed_decor": dict(self.placed_decor),
			"unlocked_decor": list(self.unlocked_decor),
		})
		return payload

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "RoomWorldState":
		"""從 JSON 存檔安全還原房間狀態；舊版存檔沒有這個欄位時自動使用預設值。"""
		if not isinstance(data, dict):
			return cls()

		raw_ball = str(data.get("bell_ball_spot") or "desk_left")
		ball_spot = raw_ball if raw_ball in ROOM_SPOTS else "desk_left"

		raw_temp = str(data.get("cat_fur_temp") or "warm")
		fur_temp = raw_temp if raw_temp in FUR_TEMP_LABELS else "warm"

		raw_sun = data.get("sunlight_spot")
		sun_spot = str(raw_sun) if isinstance(raw_sun, str) and raw_sun in ROOM_SPOTS else None

		raw_scene = str(data.get("outside_scene") or "sunbeam_quiet")
		outside_scene = raw_scene if raw_scene in OUTSIDE_SCENE_LABELS else "sunbeam_quiet"

		try:
			fur_until = float(data.get("fur_temp_until_ts", 0.0))
		except (TypeError, ValueError):
			fur_until = 0.0

		try:
			last_update = float(data.get("last_world_update_ts", 0.0))
		except (TypeError, ValueError):
			last_update = 0.0

		raw_territory = str(data.get("last_app_territory") or "desk_right")
		territory = raw_territory if raw_territory in ROOM_SPOTS else "desk_right"

		# 完整保留所有字串代號（含未來版本新增的區域格點與家具 ID），避免版本更新遺失資料
		unlocked_decor: List[str] = []
		raw_unlocked = data.get("unlocked_decor")
		if isinstance(raw_unlocked, list):
			for d in raw_unlocked:
				ds = str(d)
				if ds and ds not in unlocked_decor:
					unlocked_decor.append(ds)
		for base_d in DEFAULT_UNLOCKED_DECORS:
			if base_d not in unlocked_decor:
				unlocked_decor.append(base_d)

		raw_placed = data.get("placed_decor")
		if isinstance(raw_placed, dict):
			placed_decor: Dict[str, str] = {}
			for slot_id, val in raw_placed.items():
				s_id = str(slot_id or "")
				d_id = str(val or "")
				if s_id and d_id:
					placed_decor[s_id] = d_id
		else:
			placed_decor = dict(DEFAULT_PLACED_DECORS)

		extra_fields = {
			str(k): v for k, v in data.items()
			if str(k) not in _KNOWN_WORLD_FIELDS
		}

		try:
			visit_until = float(data.get("visit_until_ts", 0.0) or 0.0)
		except (TypeError, ValueError):
			visit_until = 0.0
		try:
			visit_cooldown = float(data.get("visit_cooldown_until_ts", 0.0) or 0.0)
		except (TypeError, ValueError):
			visit_cooldown = 0.0

		return cls(
			food_bowl_level=_clamp_pct(int(data.get("food_bowl_level", 80))),
			water_bowl_level=_clamp_pct(int(data.get("water_bowl_level", 85))),
			bell_ball_spot=ball_spot,
			desk_cup_knocked=bool(data.get("desk_cup_knocked", False)),
			scratcher_wear=_clamp_pct(int(data.get("scratcher_wear", 10))),
			cat_fur_temp=fur_temp,
			fur_temp_until_ts=fur_until,
			sunlight_spot=sun_spot,
			outside_scene=outside_scene,
			last_world_update_ts=last_update,
			last_cat_action_summary=str(data.get("last_cat_action_summary") or ""),
			pc_heat_warm=bool(data.get("pc_heat_warm", False)),
			recycle_bin_count=max(0, int(data.get("recycle_bin_count", 0))),
			last_app_territory=territory,
			user_room_id=str(data.get("user_room_id") or "desktop_home"),
			cat_room_id=str(data.get("cat_room_id") or "desktop_home"),
			visit_until_ts=visit_until,
			visit_cooldown_until_ts=visit_cooldown,
			placed_decor=placed_decor,
			unlocked_decor=unlocked_decor,
			extra_fields=extra_fields,
		)


class WorldEngine:
	"""負責推動房間物理因果、日照推移與貓咪自主生活循環的世界核心。"""

	def __init__(
		self,
		state: Optional[RoomWorldState] = None,
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
	):
		self.state = state or RoomWorldState()
		self.rng = rng or random.Random()
		self.clock = clock or time.time

	def update_environment(
		self,
		hour: int,
		weather: str,
		now_ts: Optional[float] = None,
		water_decay_factor: float = 1.0,
		unlocked_zones: Optional[Sequence[str]] = None,
	) -> None:
		"""依照目前小時、天氣與已擴建區域更新太陽光斑、窗外聲景，以及水碗蒸發與毛溫回溫。"""
		now = self.clock() if now_ts is None else now_ts
		has_window = unlocked_zones is None or "sunny_window" in unlocked_zones
		has_balcony = unlocked_zones is not None and "sun_balcony" in unlocked_zones

		if weather == "rainy":
			self.state.sunlight_spot = None
			self.state.outside_scene = "rain_window"
		elif 6 <= hour <= 10:
			if has_balcony and hour >= 8:
				self.state.sunlight_spot = "balcony"
			elif has_window and hour >= 8:
				self.state.sunlight_spot = "window_sill"
			else:
				self.state.sunlight_spot = "desk_right" if hour >= 8 else None
			self.state.outside_scene = "morning_birds" if (has_window or has_balcony) else "sunbeam_quiet"
		elif 11 <= hour <= 15:
			self.state.sunlight_spot = "balcony" if (has_balcony and weather == "sunny") else "desk_right"
			self.state.outside_scene = "sunbeam_quiet"
		elif 16 <= hour <= 18:
			self.state.sunlight_spot = "cardboard_box"
			self.state.outside_scene = "dusk_breeze"
		else:
			self.state.sunlight_spot = None
			self.state.outside_scene = "night_still"

		# 隨經過時間慢慢蒸發水碗裡的水分（每小時約少 3% × 飲水設備減緩倍率），至少累積超過約 20 分鐘才扣除
		if self.state.last_world_update_ts > 0 and now > self.state.last_world_update_ts:
			elapsed_hours = (now - self.state.last_world_update_ts) / 3600.0
			if elapsed_hours >= 0.34:
				factor = max(0.1, float(water_decay_factor))
				evaporated = int(elapsed_hours * 3.0 * factor)
				if evaporated > 0:
					self.state.water_bowl_level = max(0, self.state.water_bowl_level - evaporated)
				self.state.last_world_update_ts = now
		elif self.state.last_world_update_ts <= 0:
			self.state.last_world_update_ts = now

		# 曬暖或微涼的毛皮體感大約維持 10 分鐘後慢慢恢復成原本常溫
		if (
			self.state.cat_fur_temp != "warm"
			and self.state.fur_temp_until_ts > 0
			and now >= self.state.fur_temp_until_ts
		):
			self.state.cat_fur_temp = "warm"
			self.state.fur_temp_until_ts = 0.0

	def update_computer_world(
		self,
		cpu_load_pct: float,
		recycle_bin_items: int,
		now_ts: Optional[float] = None,
	) -> None:
		"""同步真實 Windows 電腦的硬體溫度感與資源回收筒垃圾數量到房間世界。"""
		self.state.pc_heat_warm = float(cpu_load_pct) >= 55.0
		self.state.recycle_bin_count = max(0, int(recycle_bin_items))

	def on_feed_meal(self) -> None:
		"""主人幫忙添飯倒水時，房間裡的飯碗與水碗真實地補滿到 100%。"""
		self.state.food_bowl_level = 100
		self.state.water_bowl_level = 100

	def on_cup_knocked(self) -> None:
		"""貓咪把桌邊的杯子真的推倒了，在主人扶起來之前它會一直倒在地上。"""
		self.state.desk_cup_knocked = True

	def reset_scratcher_wear(self) -> None:
		"""換上全新替換貓抓板後，立刻將抓板磨損度歸零。"""
		self.state.scratcher_wear = 0

	def on_cat_visited_spot(
		self,
		spot_id: str,
		weather: str,
		now_ts: Optional[float] = None,
	) -> None:
		"""紀錄貓咪剛去過哪個角落造成的環境因果：日曬暖毛、窗邊吹風微涼或抓花貓抓板。"""
		now = self.clock() if now_ts is None else now_ts
		if spot_id == "window_sill" and weather in ("rainy", "cozy_winter"):
			self.state.cat_fur_temp = "cool_breeze"
			self.state.fur_temp_until_ts = now + 600.0
		elif spot_id == "pc_vent" and self.state.pc_heat_warm:
			self.state.cat_fur_temp = "vent_warm"
			self.state.fur_temp_until_ts = now + 600.0
		elif self.state.sunlight_spot is not None and spot_id == self.state.sunlight_spot:
			self.state.cat_fur_temp = "sun_baked"
			self.state.fur_temp_until_ts = now + 600.0

		if spot_id == "scratch_post":
			self.state.scratcher_wear = _clamp_pct(self.state.scratcher_wear + 12)

	def get_fur_sensation_note(self, now_ts: Optional[float] = None) -> str:
		"""取得目前摸貓咪時會感受到的毛皮體感文字（常溫時回傳空字串不干擾）。"""
		now = self.clock() if now_ts is None else now_ts
		if (
			self.state.cat_fur_temp != "warm"
			and self.state.fur_temp_until_ts > 0
			and now >= self.state.fur_temp_until_ts
		):
			self.state.cat_fur_temp = "warm"
			self.state.fur_temp_until_ts = 0.0
		return FUR_TEMP_LABELS.get(self.state.cat_fur_temp, "")

	def needs_room_tidy(self) -> bool:
		"""判斷房間裡是不是有倒地的杯子、見底的水碗或抓爛的貓抓板急需整理。"""
		return (
			self.state.desk_cup_knocked
			or self.state.water_bowl_level <= 20
			or self.state.scratcher_wear >= 85
		)

	def get_tidy_label(self) -> str:
		"""動態組出互動清單上顯示的「整理房間」提示，有狀況就直接寫出來。"""
		chores: List[str] = []
		if self.state.desk_cup_knocked:
			chores.append(_("扶起桌邊杯子"))
		if self.state.water_bowl_level <= 20:
			chores.append(_("幫水碗補水"))
		if self.state.scratcher_wear >= 85:
			chores.append(_("換新貓抓板"))
		if chores:
			return _("整理房間（{items}）").format(items="、".join(chores))
		return _("整理房間（巡視水碗與貓抓板）")

	def tidy_room(self, cat_name: str) -> Dict[str, object]:
		"""動手收拾房間：扶正杯子、補滿乾淨飲水、或更換磨損的貓抓板。"""
		cleaned: List[str] = []
		cue = "bowl_clink"
		pos = ROOM_SPOTS["water_bowl"][0]

		if self.state.desk_cup_knocked:
			self.state.desk_cup_knocked = False
			cleaned.append(_("扶起桌邊被推倒的杯子"))
			cue = "cup_telegraph"
			pos = ROOM_SPOTS["desk_right"][0]

		if self.state.water_bowl_level < 100:
			self.state.water_bowl_level = 100
			cleaned.append(_("幫水碗倒滿乾淨的水"))
			if cue == "bowl_clink":
				cue = "fountain_water"
				pos = ROOM_SPOTS["water_bowl"][0]

		# 飯碗乾乾剩不到六成就一併補滿，不用再另外跑去餵正餐才補得到碗
		if self.state.food_bowl_level <= 60:
			self.state.food_bowl_level = 100
			cleaned.append(_("把飯碗添滿香脆乾乾"))
			if cue == "bowl_clink":
				cue = "eat_crunch"
				pos = ROOM_SPOTS["food_bowl"][0]

		if self.state.scratcher_wear >= 60:
			self.state.scratcher_wear = 0
			cleaned.append(_("換上全新香香的貓抓板"))
			if cue == "bowl_clink":
				cue = "cardboard_rustle"
				pos = ROOM_SPOTS["scratch_post"][0]

		if cleaned:
			msg = _("你起身整理了一下房間：{items}。{name}歪頭看著你忙進忙出。").format(
				items="、".join(cleaned),
				name=cat_name,
			)
		else:
			msg = _("你巡了一圈房間，水碗還有水、杯子好端端立著，一切都很整齊！")

		self.state.last_cat_action_summary = msg
		return {
			"cleaned": cleaned,
			"cue": cue,
			"pos": pos,
			"narration": msg,
		}

	def _build_step_result(
		self,
		action: str,
		target_spot: str,
		cue: str,
		summary: str,
		move_cue: Optional[str] = "paw_steps",
		followup_cue: Optional[str] = None,
		narration: Optional[str] = None,
		satiety_delta: int = 0,
		mood_delta: int = 0,
		ball_from_spot: Optional[str] = None,
		ball_to_spot: Optional[str] = None,
	) -> Dict[str, object]:
		"""統一打包貓咪自主世界行動的結果並更新最近一次真實生活切片。"""
		self.state.last_cat_action_summary = summary
		result: Dict[str, object] = {
			"action": action,
			"target_spot": target_spot,
			"move_cue": move_cue,
			"cue": cue,
			"followup_cue": followup_cue,
			"acoustic_env": SPOT_ACOUSTICS.get(target_spot, "intimate"),
			"narration": narration,
			"satiety_delta": satiety_delta,
			"mood_delta": mood_delta,
		}
		if ball_from_spot is not None and ball_to_spot is not None:
			result["ball_from_spot"] = ball_from_spot
			result["ball_to_spot"] = ball_to_spot
		return result

	def decide_autonomous_step(
		self,
		cat_name: str,
		current_spot: str,
		satiety: int,
		energy: int,
		mood: int,
		weather: str,
		hour: int,
		now_ts: Optional[float] = None,
		unlocked_zones: Optional[Sequence[str]] = None,
	) -> Dict[str, object]:
		"""依據飢餓、水位、陽光、倒地杯子、玩具位置與已擴建區域，決定貓咪下一步最真實的自主生活。"""
		now = self.clock() if now_ts is None else now_ts
		has_window = unlocked_zones is None or "sunny_window" in unlocked_zones
		has_balcony = unlocked_zones is not None and "sun_balcony" in unlocked_zones
		self.update_environment(hour, weather, now, unlocked_zones=unlocked_zones)

		# 1. 有點餓且飯碗還有乾乾：自己走去飯碗咔滋吃幾口，碗裡的糧也會真實變少
		if satiety <= 55 and self.state.food_bowl_level >= 15:
			self.state.food_bowl_level = max(0, self.state.food_bowl_level - 25)
			summary = _("{name}自己跑去飯碗吃了幾口乾乾。").format(name=cat_name)
			return self._build_step_result(
				action="autonomous_eat",
				target_spot="food_bowl",
				cue="eat_crunch",
				summary=summary,
				satiety_delta=22,
				mood_delta=5,
			)

		# 2. 餓了但飯碗空了：走去拍空碗提醒主人該補飯
		if satiety <= 40 and self.state.food_bowl_level < 15:
			msg = _("{name}走去飯碗旁撥了撥，發現乾乾已經見底了。").format(name=cat_name)
			return self._build_step_result(
				action="empty_food_bowl",
				target_spot="food_bowl",
				cue="bowl_clink",
				followup_cue="meow_complain",
				summary=msg,
				narration=msg,
			)

		# 3. 水碗快見底了：蹲在水碗旁撥兩聲提醒你加水
		if self.state.water_bowl_level <= 15:
			msg = _("{name}蹲在乾掉的水碗旁輕拍碗邊提醒你加水。").format(name=cat_name)
			return self._build_step_result(
				action="empty_water_bowl",
				target_spot="water_bowl",
				cue="bowl_clink",
				summary=msg,
				narration=msg,
			)

		# 4. 偶爾口渴自己去水碗舔幾口水
		if self.state.water_bowl_level >= 15 and self.rng.random() < 0.22:
			self.state.water_bowl_level = max(0, self.state.water_bowl_level - 15)
			summary = _("{name}自己走去左邊水碗吧唧吧唧喝了幾口水。").format(name=cat_name)
			return self._build_step_result(
				action="autonomous_drink",
				target_spot="water_bowl",
				cue="drink_lap",
				summary=summary,
				mood_delta=2,
			)

		# 5. 杯子剛推倒還沒扶起來：會故意回去再撥兩下倒在地上的杯子
		if self.state.desk_cup_knocked and self.rng.random() < 0.30:
			summary = _("{name}跑去聞了聞還沒撿起來的倒地杯子，又用爪子輕推了一下。").format(name=cat_name)
			return self._build_step_result(
				action="poke_fallen_cup",
				target_spot="desk_right",
				cue="cup_telegraph",
				summary=summary,
			)

		# 6. 電腦正在忙碌發熱時，貓咪會跑去電腦散熱口吹暖風呼嚕取暖
		if self.state.pc_heat_warm and current_spot != "pc_vent" and energy <= 75 and self.rng.random() < 0.45:
			self.on_cat_visited_spot("pc_vent", weather, now)
			summary = _("{name}發現電腦散熱口正吹著暖風，立刻跑去趴著取暖呼嚕。").format(name=cat_name)
			return self._build_step_result(
				action="warm_by_pc_vent",
				target_spot="pc_vent",
				cue="purr_soft",
				summary=summary,
				mood_delta=4,
			)

		# 6.5 有陽光灑進特定角落且貓咪沒那麼狂躁時，循著太陽光斑過去打滾曬毛
		sun_spot = self.state.sunlight_spot
		if sun_spot is not None and current_spot != sun_spot and energy <= 75 and self.rng.random() < 0.45:
			self.on_cat_visited_spot(sun_spot, weather, now)
			spot_name = ROOM_SPOTS[sun_spot][1]
			summary = _("{name}追著陽光跑到{spot}伸懶腰曬太陽。").format(name=cat_name, spot=spot_name)
			return self._build_step_result(
				action="follow_sunbeam",
				target_spot=sun_spot,
				cue="stretch_yawn",
				summary=summary,
				mood_delta=4,
			)

		# 7. 精力不錯時，跑去原本停著鈴鐺球的地方把球撥滾去另一個角落（球會真的留在新角落）
		if energy >= 45 and self.rng.random() < 0.35:
			old_ball_spot = self.state.bell_ball_spot
			candidates = [spot for spot in BALL_PLAY_SPOTS if spot != old_ball_spot]
			dest_spot = self.rng.choice(candidates)
			self.state.bell_ball_spot = dest_spot
			dest_name = ROOM_SPOTS[dest_spot][1]
			summary = _("{name}一路追著鈴鐺球跑，把球撥停在{spot}了。").format(
				name=cat_name,
				spot=dest_name,
			)
			return self._build_step_result(
				action="bat_bell_ball",
				target_spot=dest_spot,
				move_cue="paw_dash",
				cue="ball_roll",
				followup_cue="collar_bell",
				summary=summary,
				mood_delta=5,
				ball_from_spot=old_ball_spot,
				ball_to_spot=dest_spot,
			)

		# 8. 貓抓板還沒全爛前偶爾跑去磨爪子並真的增加磨損度
		if self.state.scratcher_wear < 95 and self.rng.random() < 0.28:
			self.on_cat_visited_spot("scratch_post", weather, now)
			summary = _("{name}走到左前方貓抓板旁邊抓了幾下磨爪子。").format(name=cat_name)
			return self._build_step_result(
				action="use_scratcher",
				target_spot="scratch_post",
				cue="scratch_post",
				summary=summary,
				mood_delta=3,
			)

		# 8.5 已擴建陽光小陽台時，有機會走到陽台吹風看鳥或曬日光浴
		if has_balcony and self.rng.random() < 0.35:
			self.on_cat_visited_spot("balcony", weather, now)
			scene = self.state.outside_scene
			if scene == "rain_window":
				return self._build_step_result(
					action="balcony_breeze",
					target_spot="balcony",
					cue="soft_rain",
					summary=_("{name}走到小陽台邊聞了聞微涼雨氣，毛梢帶回一點點濕潤涼意。").format(name=cat_name),
				)
			return self._build_step_result(
				action="balcony_sun",
				target_spot="balcony",
				cue="chirp_ekekek" if scene == "morning_birds" else "stretch_yawn",
				summary=_("{name}散步到陽光小陽台吹風曬太陽，順便看看外面的小麻雀。").format(name=cat_name),
				mood_delta=3,
			)

		# 9. 其他時間依已擴建區域巡邏：有窗台才跳上窗台，否則在書桌或小紙箱附近張望
		if has_window:
			self.on_cat_visited_spot("window_sill", weather, now)
			scene = self.state.outside_scene
			if scene == "morning_birds":
				cue = "chirp_ekekek"
				summary = _("{name}蹲在窗台看著窗外小鳥，嘴巴喀喀抖動。").format(name=cat_name)
			elif scene == "rain_window":
				cue = "soft_rain"
				summary = _("{name}靠在窗台聽窗外的雨聲，毛梢沾到一點點微涼水氣。").format(name=cat_name)
			else:
				cue = "meow_curious"
				summary = _("{name}跳上窗台巡視了一下外面的世界。").format(name=cat_name)
			return self._build_step_result(
				action="watch_window",
				target_spot="window_sill",
				cue=cue,
				summary=summary,
			)

		patrol_spot = self.rng.choice(("desk_right", "cardboard_box"))
		return self._build_step_result(
			action="patrol_corner",
			target_spot=patrol_spot,
			cue="meow_curious" if patrol_spot == "desk_right" else "cardboard_rustle",
			summary=_("{name}在書桌旁小角落繞了一圈，好奇四處聞聞。").format(name=cat_name),
		)

	def describe_room_snapshot(
		self,
		cat_name: str,
		current_spot: str,
		now_ts: Optional[float] = None,
	) -> str:
		"""用感官白話描繪此刻房間裡的一切：貓在哪、剛做了什麼、陽光與每樣物品的現況。"""
		now = self.clock() if now_ts is None else now_ts
		spot_name = ROOM_SPOTS.get(current_spot, ROOM_SPOTS["desk_right"])[1]
		outside_text = OUTSIDE_SCENE_LABELS.get(self.state.outside_scene, "")
		sun_note = (
			_("太陽正照在{spot}。").format(spot=ROOM_SPOTS[self.state.sunlight_spot][1])
			if self.state.sunlight_spot in ROOM_SPOTS
			else _("現在房間裡沒有直射陽光。")
		)

		food_word = _("滿的") if self.state.food_bowl_level >= 70 else (_("剩約一半") if self.state.food_bowl_level >= 25 else _("快見底了"))
		water_word = _("充足") if self.state.water_bowl_level >= 60 else (_("少了一半") if self.state.water_bowl_level >= 20 else _("快乾了"))
		ball_spot_name = ROOM_SPOTS.get(self.state.bell_ball_spot, ROOM_SPOTS["desk_left"])[1]

		parts: List[str] = [
			_("你靜靜聽了一下整個房間：{name}目前在{spot}。").format(name=cat_name, spot=spot_name),
		]
		if self.state.last_cat_action_summary:
			parts.append(self.state.last_cat_action_summary)

		fur_note = self.get_fur_sensation_note(now)
		if fur_note:
			parts.append(fur_note.strip("（）"))

		if outside_text:
			parts.append(f"{outside_text}，{sun_note}")
		else:
			parts.append(sun_note)

		parts.append(
			_("左後方飯碗的乾乾{food}，水碗水量{water}，鈴鐺球現在停在{ball}。").format(
				food=food_word,
				water=water_word,
				ball=ball_spot_name,
			)
		)
		if self.state.desk_cup_knocked:
			parts.append(_("對了，剛剛被推倒的杯子還橫躺在書桌旁還沒扶起來。"))
		if self.state.scratcher_wear >= 80:
			parts.append(_("左前方的貓抓板也快被牠抓爛了。"))
		if self.state.pc_heat_warm:
			parts.append(_("電腦散熱口正吹著暖烘烘的風，是牠的天然暖氣。"))
		if self.state.recycle_bin_count > 0:
			parts.append(
				_("資源回收筒裡還留著 {count} 樣東西等牠去翻塑膠袋。").format(
					count=self.state.recycle_bin_count,
				)
			)

		return " ".join(parts)

	def is_same_room(self) -> bool:
		"""判斷玩家目前與貓咪是否待在同一個房間（桌面主房間或同一視窗次要房間）。"""
		return self.state.user_room_id == self.state.cat_room_id

	def set_user_room(self, room_id: str) -> bool:
		"""更新玩家目前所在的房間，並回傳是否真正跨房切換了。"""
		clean = room_id or "desktop_home"
		changed = clean != self.state.user_room_id
		self.state.user_room_id = clean
		return changed

	def move_cat_to_room(self, room_id: str, now_ts: float, stay_sec: float = 0.0) -> None:
		"""將貓咪移動到指定房間（桌面主房間或某個次要視窗房間），並設定停留期限。"""
		self.state.cat_room_id = room_id or "desktop_home"
		if self.state.cat_room_id == "desktop_home":
			self.state.visit_until_ts = 0.0
		else:
			self.state.visit_until_ts = now_ts + max(60.0, stay_sec)

	def evaluate_room_visit(
		self,
		now_ts: float,
		door_mode: str,
		activity_mode: str,
		clingy: int,
		boldness: int,
		last_interaction_ts: float,
		energy: int,
	) -> Optional[Dict[str, object]]:
		"""管理貓咪的跨房串門子 AI：想你時推門進次要視窗陪你，待夠或想睡就回桌面主房間。"""
		u_room = self.state.user_room_id
		c_room = self.state.cat_room_id

		# 1. 貓目前在次要房間：時間到、想睡覺、玩家把門關上、或玩家已去別的視窗，便回桌面主房間
		if c_room != "desktop_home":
			should_leave = (
				(self.state.visit_until_ts > 0.0 and now_ts >= self.state.visit_until_ts)
				or activity_mode == "sleeping"
				or door_mode == "closed"
				or c_room != u_room
			)
			if should_leave:
				prev_room = c_room
				self.state.cat_room_id = "desktop_home"
				self.state.visit_until_ts = 0.0
				self.state.visit_cooldown_until_ts = now_ts + self.rng.uniform(360.0, 720.0)
				return {
					"event": "cat_returned_home",
					"from_room": prev_room,
					"room_id": "desktop_home",
				}
			return None

		# 2. 貓在桌面主房間、玩家在其他視窗、門開著且清醒不困：依想念程度與個性推門串門子
		if (
			u_room != "desktop_home"
			and door_mode == "ajar"
			and activity_mode != "sleeping"
			and energy >= 30
			and now_ts >= self.state.visit_cooldown_until_ts
		):
			away_sec = max(0.0, now_ts - last_interaction_ts)
			visit_prob = 0.14 + max(0, clingy - 50) * 0.005 + max(0, boldness - 50) * 0.003
			if away_sec >= 180.0:
				visit_prob += 0.28
			if self.rng.random() < min(0.55, visit_prob):
				stay_sec = self.rng.uniform(210.0, 480.0)
				self.move_cat_to_room(u_room, now_ts, stay_sec=stay_sec)
				return {
					"event": "cat_entered_room",
					"room_id": u_room,
					"stay_sec": stay_sec,
				}
		return None

	def place_decor(
		self,
		slot_id: str,
		decor_id: str,
		allowed_slots: Optional[Sequence[str]] = None,
		allowed_decors: Optional[Sequence[str]] = None,
	) -> bool:
		"""在主房間已解鎖的方位格點擺上已擁有的裝飾物件；傳入空字串則撤下該格點的擺設。"""
		if slot_id not in ROOM_DECOR_SLOTS:
			return False
		if allowed_slots is not None and slot_id not in allowed_slots:
			return False
		if not decor_id:
			self.state.placed_decor.pop(slot_id, None)
			return True
		owned_pool = allowed_decors if allowed_decors is not None else self.state.unlocked_decor
		if decor_id not in DECOR_CATALOG or decor_id not in owned_pool:
			return False
		self.state.placed_decor[slot_id] = decor_id
		return True

	def pick_decor_activity(
		self,
		cat_name: str,
		allowed_slots: Optional[Sequence[str]] = None,
	) -> Optional[Dict[str, object]]:
		"""從主房間已解鎖且擺放的裝飾物件挑一件讓貓咪去玩，直接從該格點的真實 3D 座標發聲。"""
		items = [
			(slot_id, DECOR_CATALOG[did])
			for slot_id, did in self.state.placed_decor.items()
			if slot_id in ROOM_DECOR_SLOTS
			and did in DECOR_CATALOG
			and (allowed_slots is None or slot_id in allowed_slots)
		]
		if not items:
			return None
		slot_id, spec = self.rng.choice(items)
		slot_label, pos = ROOM_DECOR_SLOTS[slot_id]
		story = spec.action_story.format(name=cat_name) if spec.action_story else _("{name}跑去玩{item}。").format(
			name=cat_name,
			item=spec.name,
		)
		return {
			"slot_id": slot_id,
			"slot_label": slot_label,
			"decor_id": spec.decor_id,
			"decor_name": spec.name,
			"pos": pos,
			"cue": spec.cue,
			"followup_cue": spec.ambient_cue,
			"acoustic_env": spec.acoustic_env,
			"narration": story,
		}

	def scan_main_room(
		self,
		cat_name: str,
		cat_spot: str,
		allowed_slots: Optional[Sequence[str]] = None,
	) -> List[Dict[str, object]]:
		"""由左至右掃描主房間目前已解鎖區域各格點的擺設、3D 座標與音效，供聽覺導覽使用。"""
		cat_coords = ROOM_SPOTS.get(cat_spot, ROOM_SPOTS["desk_right"])[0]
		entries: List[Dict[str, object]] = []
		for slot_id in ROOM_DECOR_SCAN_ORDER:
			if allowed_slots is not None and slot_id not in allowed_slots:
				continue
			slot_label, pos = ROOM_DECOR_SLOTS[slot_id]
			decor_id = self.state.placed_decor.get(slot_id, "")
			spec = DECOR_CATALOG.get(decor_id) if decor_id else None
			dist_to_cat = ((pos[0] - cat_coords[0]) ** 2 + (pos[1] - cat_coords[1]) ** 2) ** 0.5
			cat_here = (self.state.cat_room_id == "desktop_home") and (dist_to_cat <= 1.25)
			entries.append({
				"slot_id": slot_id,
				"slot_label": slot_label,
				"pos": pos,
				"decor_id": spec.decor_id if spec else "",
				"decor_name": spec.name if spec else _("空著的角落"),
				"cue": spec.cue if spec else "paw_steps",
				"acoustic_env": spec.acoustic_env if spec else "room_reverb",
				"cat_nearby": cat_here,
				"cat_name": cat_name,
			})
		return entries
