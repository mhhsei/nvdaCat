"""活體貓咪進階生活系統：集中管理 22 項生活因果、感官回憶、真實生活連動與長期社交。

設計原則：
1. 獨立且向前相容：所有狀態皆以頂層欄位 ``life`` 寫入存檔，舊版存檔沒有此欄位也能無痛啟動。
2. 純 Python 標準庫：不依賴外部套件，背景運算只需微秒級，絕不阻塞 NVDA 主執行緒。
3. 因果一致：貓砂太久沒鏟會尿在腳踏墊、換毛季沒梳毛會吐毛球、開會自動安靜、
   剛領養前幾天躲床底、網購紙箱永遠比貴玩具香、冬天窩在筆電散熱口取暖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime
import json
import random
import time
from typing import Any, Dict, List, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 房間角落位置（與 audio_engine.ROOM_SPOTS 保持座標一致）
LITTER_SPOT = "litter_corner"
MAT_SPOT = "desk_left"
BED_UNDER_SPOT = "under_bed"
WINDOW_SILL_SPOT = "window_sill"
WALL_CORNER_SPOT = "scratch_post"
LAP_SPOT = "lap"
PC_VENT_SPOT = "pc_vent"
CARDBOARD_SPOT = "cardboard_box"
DOOR_SPOT = "desk_right"

# 生命成長階段的聽覺與體能參數（絕不強制死亡，老年模式可由玩家自由開關）
LIFE_STAGE_SPECS: Dict[str, Dict[str, Any]] = {
	"kitten": {
		"label": _("幼貓"),
		"pitch_mult": 1.24,
		"step_speed": 1.25,
		"jump_power": 0.72,
		"description": _("叫聲奶氣高亢、腳步輕快亂跳、好奇心爆棚"),
	},
	"adult": {
		"label": _("成貓"),
		"pitch_mult": 1.0,
		"step_speed": 1.0,
		"jump_power": 1.0,
		"description": _("精神穩定、步伐俐落，跳上書桌輕輕鬆鬆"),
	},
	"senior": {
		"label": _("老貓"),
		"pitch_mult": 0.86,
		"step_speed": 0.72,
		"jump_power": 0.62,
		"description": _("聲音低沉溫柔、腳步慢慢的，特別喜歡溫暖安靜地陪在你身邊"),
	},
}

# 預設第二隻貓的候選名字
DEFAULT_SECOND_CAT_NAMES: Tuple[str, ...] = (
	_("麻糬"),
	_("布丁"),
	_("可可"),
	_("奶茶"),
	_("芝麻"),
	_("湯圓"),
)

# 窗外鄰居貓的名字與性格描述
NEIGHBOR_CAT_PROFILES: Tuple[Tuple[str, str], ...] = (
	(_("隔壁的三花"), _("霸氣又愛管閒事")),
	(_("樓上的橘胖"), _("圓滾滾但嗓門超大")),
	(_("巷口的黑貓"), _("神秘高冷，眼神像偵探")),
	(_("對窗的賓士"), _("最喜歡隔著玻璃開貓咪高峰會")),
)

# 聖誕樹鈴鐺與過年鞭炮等季節標籤
SEASON_LABELS: Dict[str, str] = {
	"spring": _("春天（換毛季）"),
	"summer": _("夏天"),
	"autumn": _("秋天（換毛季）"),
	"winter": _("冬天"),
}


def detect_season_and_festival(today: Optional[datetime.date] = None) -> Tuple[str, str]:
	"""依日期判斷目前季節與節日代號。

	回傳 ``(season_id, festival_id)``，festival_id 可能為 ``christmas``、``lunar_new_year`` 或 ``none``。
	"""
	d = today or datetime.date.today()
	month = d.month
	day = d.day
	if month in (3, 4, 5):
		season = "spring"
	elif month in (6, 7, 8):
		season = "summer"
	elif month in (9, 10, 11):
		season = "autumn"
	else:
		season = "winter"

	if month == 12 and 1 <= day <= 31:
		return season, "christmas"
	# 農曆春節通常落在 1 月底到 2 月中旬，簡化覆蓋常見放鞭炮區間
	if (month == 1 and day >= 20) or (month == 2 and day <= 20):
		return season, "lunar_new_year"
	return season, "none"


def is_shedding_season(today: Optional[datetime.date] = None) -> bool:
	"""春秋換毛季（3～5 月、9～11 月）毛球風險顯著提高。"""
	season, _ = detect_season_and_festival(today)
	return season in ("spring", "autumn")


@dataclass
class LitterBoxState:
	"""貓砂盆與腳踏墊的因果狀態：太久沒鏟就會改尿在主人腳踏墊上。"""

	uses_since_scoop: int = 0
	mat_accident: bool = False
	last_use_ts: float = 0.0
	last_scoop_ts: float = 0.0

	def use_litter(self, cleanliness: int, now_ts: float) -> Dict[str, Any]:
		"""讓貓咪上廁所：乾淨時在貓砂盆嗅、扒砂、埋好得意跑走；太髒時改尿腳踏墊。"""
		self.last_use_ts = now_ts
		if cleanliness <= 25 or self.uses_since_scoop >= 4:
			self.mat_accident = True
			return {
				"event": "litter_mat_accident",
				"cue": "litter_accident",
				"spot": MAT_SPOT,
				"on_mat": True,
				"narration": _("貓砂盆太久沒鏟了！牠嫌棄地走開，默默改尿在你的腳踏墊上……快去鏟屎並清乾淨吧！"),
			}
		self.uses_since_scoop += 1
		return {
			"event": "litter_used",
			"cue": "litter_dig",
			"spot": LITTER_SPOT,
			"on_mat": False,
			"narration": _("聽到牠先用鼻子嗅了嗅貓砂盆，接著嘩啦嘩啦扒砂、認真埋好，最後一臉得意地小跑離開。"),
		}

	def scoop(self, now_ts: float) -> Dict[str, Any]:
		"""鏟屎並順手把弄髒的腳踏墊清洗乾淨。"""
		had_accident = self.mat_accident
		had_uses = self.uses_since_scoop
		self.uses_since_scoop = 0
		self.mat_accident = False
		self.last_scoop_ts = now_ts
		return {
			"had_accident": had_accident,
			"cleared_uses": had_uses,
		}

	def to_dict(self) -> Dict[str, Any]:
		return {
			"uses_since_scoop": self.uses_since_scoop,
			"mat_accident": self.mat_accident,
			"last_use_ts": self.last_use_ts,
			"last_scoop_ts": self.last_scoop_ts,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "LitterBoxState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			uses_since_scoop=max(0, int(data.get("uses_since_scoop", 0) or 0)),
			mat_accident=bool(data.get("mat_accident", False)),
			last_use_ts=float(data.get("last_use_ts", 0.0) or 0.0),
			last_scoop_ts=float(data.get("last_scoop_ts", 0.0) or 0.0),
		)


@dataclass
class HairballState:
	"""毛球系統：換毛季太久沒梳毛，半夜會嘔吐在地毯上，不清掉之後還會踩到。"""

	carpet_hairball: bool = False
	last_brush_ts: float = 0.0
	last_hairball_ts: float = 0.0
	stepped_count: int = 0

	def needs_brushing(self, now_ts: float, today: Optional[datetime.date] = None) -> bool:
		"""換毛季超過 2 天沒梳毛就會累積毛球風險。"""
		if self.last_brush_ts <= 0.0:
			return is_shedding_season(today)
		threshold = 48 * 3600 if is_shedding_season(today) else 120 * 3600
		return (now_ts - self.last_brush_ts) >= threshold

	def brush(self, now_ts: float) -> None:
		"""幫貓咪梳毛，重置毛球累積時間。"""
		self.last_brush_ts = now_ts

	def trigger_cough(self, now_ts: float) -> Dict[str, Any]:
		"""觸發貓咪吐毛球事件。"""
		self.carpet_hairball = True
		self.last_hairball_ts = now_ts
		return {
			"event": "hairball_cough",
			"cue": "hairball_cough",
			"spot": WALL_CORNER_SPOT,
			"narration": _("「嘔、嘔、嘔……」牠在暗處吐了一顆毛球在地毯上。記得趕快清掉，不然等一下可能會踩到！"),
		}

	def step_on_if_present(self) -> Optional[Dict[str, Any]]:
		"""沒清毛球就走過地毯，有可能不小心踩到。"""
		if not self.carpet_hairball:
			return None
		self.stepped_count += 1
		return {
			"event": "hairball_stepped",
			"cue": "squish_step",
			"narration": _("哎呀！你好像踩到地毯上還沒清掉的毛球了，軟軟溫溫的……快去清理毛球吧！"),
		}

	def clean(self) -> bool:
		"""清理地毯上的毛球，回傳原本是否有毛球。"""
		had = self.carpet_hairball
		self.carpet_hairball = False
		return had

	def to_dict(self) -> Dict[str, Any]:
		return {
			"carpet_hairball": self.carpet_hairball,
			"last_brush_ts": self.last_brush_ts,
			"last_hairball_ts": self.last_hairball_ts,
			"stepped_count": self.stepped_count,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "HairballState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			carpet_hairball=bool(data.get("carpet_hairball", False)),
			last_brush_ts=float(data.get("last_brush_ts", 0.0) or 0.0),
			last_hairball_ts=float(data.get("last_hairball_ts", 0.0) or 0.0),
			stepped_count=max(0, int(data.get("stepped_count", 0) or 0)),
		)


@dataclass
class SoundAlbumEntry:
	"""聲音相簿的一則聽覺回憶。"""

	entry_id: str
	title: str
	cue: str
	description: str
	recorded_at: str
	spot: str = LAP_SPOT
	pitch_mult: float = 1.0

	def to_dict(self) -> Dict[str, Any]:
		return {
			"entry_id": self.entry_id,
			"title": self.title,
			"cue": self.cue,
			"description": self.description,
			"recorded_at": self.recorded_at,
			"spot": self.spot,
			"pitch_mult": round(float(self.pitch_mult), 3),
		}

	@classmethod
	def from_dict(cls, data: Dict[str, Any]) -> "SoundAlbumEntry":
		return cls(
			entry_id=str(data.get("entry_id") or ""),
			title=str(data.get("title") or ""),
			cue=str(data.get("cue") or "purr_soft"),
			description=str(data.get("description") or ""),
			recorded_at=str(data.get("recorded_at") or ""),
			spot=str(data.get("spot") or LAP_SPOT),
			pitch_mult=float(data.get("pitch_mult", 1.0) or 1.0),
		)


@dataclass
class SoundAlbum:
	"""自動收藏貓咪難得時刻的聲音相簿，讓視障使用者用聽的翻閱回憶。"""

	entries: List[SoundAlbumEntry] = field(default_factory=list)
	max_entries: int = 50

	def record(
		self,
		entry_id: str,
		title: str,
		cue: str,
		description: str,
		date_str: str,
		spot: str = LAP_SPOT,
		pitch_mult: float = 1.0,
		unique: bool = True,
	) -> bool:
		"""新增一則聲音回憶；若 ``unique=True`` 且已存在相同 ``entry_id`` 則不重複收錄。"""
		if unique and any(e.entry_id == entry_id for e in self.entries):
			return False
		self.entries.append(SoundAlbumEntry(
			entry_id=entry_id,
			title=title,
			cue=cue,
			description=description,
			recorded_at=date_str,
			spot=spot,
			pitch_mult=pitch_mult,
		))
		if len(self.entries) > self.max_entries:
			self.entries = self.entries[-self.max_entries:]
		return True

	def get_latest(self) -> Optional[SoundAlbumEntry]:
		return self.entries[-1] if self.entries else None

	def to_dict(self) -> Dict[str, Any]:
		return {"entries": [e.to_dict() for e in self.entries]}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SoundAlbum":
		if not isinstance(data, dict):
			return cls()
		raw = data.get("entries")
		entries: List[SoundAlbumEntry] = []
		if isinstance(raw, list):
			for item in raw:
				if isinstance(item, dict) and item.get("entry_id"):
					entries.append(SoundAlbumEntry.from_dict(item))
		return cls(entries=entries[-50:])


# 鬧鐘響起期間三階段的「貓叫＋動作」輪播庫：直到主人安撫關鬧鐘才停止
ALARM_STAGE_ACTIONS: Dict[int, Tuple[Tuple[str, str, str], ...]] = {
	0: (
		("alarm_meow_soft", BED_UNDER_SPOT, _("牠在床邊輕輕「喵～」了一聲，歪著頭等你張開眼睛。")),
		("step_soft", LAP_SPOT, _("牠躡手躡腳跳上床，在被子上踩踩奶、輕輕呼嚕叫你起床。")),
		("nose_boop", LAP_SPOT, _("牠把濕濕涼涼的小鼻子湊到你臉頰旁蹭了兩下：「起床啦～」")),
	),
	1: (
		("alarm_face_step", LAP_SPOT, _("你還在賴床！牠直接走過來，用溫溫的小肉球輕輕踩在你的臉上。")),
		("alarm_pat_head", LAP_SPOT, _("牠站到你枕頭邊「啪啪啪」連拍你的頭，催你快點起來。")),
		("tuck_blanket", LAP_SPOT, _("牠咬住你的被角用力扯了兩下，還發出不滿的「唔喵！」")),
	),
	2: (
		("alarm_urgent_meow", LAP_SPOT, _("緊急起床警報！牠對著你耳朵狂喵還踩來踩去，再不起床牠要生氣啦！")),
		("alarm_pat_head", LAP_SPOT, _("牠在你胸口來回踏步「噠噠噠」，整隻貓像會發聲的小石頭壓著你不放。")),
		("cup_telegraph", DOOR_SPOT, _("牠警告似地跳到床頭櫃邊，用爪子輕敲桌上的東西催你立刻起床！")),
	),
}


@dataclass
class AlarmState:
	"""清晨踩臉鬧鐘：到點後會持續貓叫與做出各種叫醒動作，直到主人安撫關鬧鐘。"""

	enabled: bool = False
	hour: int = 7
	minute: int = 30
	ringing: bool = False
	snooze_stage: int = 0
	ring_started_ts: float = 0.0
	action_cursor: int = 0
	last_triggered_date: str = ""
	last_ring_ts: float = 0.0

	def set_time(self, hour: int, minute: int, enabled: bool = True) -> None:
		"""設定鬧鐘時間並自動限制合法時分。"""
		self.hour = max(0, min(23, int(hour)))
		self.minute = max(0, min(59, int(minute)))
		self.enabled = bool(enabled)
		self.ringing = False
		self.snooze_stage = 0
		self.ring_started_ts = 0.0
		self.action_cursor = 0

	def format_time(self) -> str:
		return f"{self.hour:02d}:{self.minute:02d}"

	def check_trigger(self, dt: datetime.datetime, now_ts: float, today_str: str) -> Optional[Dict[str, Any]]:
		"""檢查是否該啟動鬧鐘，或在響鈴期間每 10 秒持續做出貓叫與各種叫醒動作。"""
		if not self.enabled:
			return None
		if self.ringing:
			# 響鈴期間每 10 秒持續發出貓叫與不同動作，直到主人按「我起床了／關鬧鐘」安撫
			if (now_ts - self.last_ring_ts) < 10.0:
				return None
			elapsed = max(0.0, now_ts - (self.ring_started_ts or self.last_ring_ts))
			if elapsed >= 180.0:
				self.snooze_stage = 2
			elif elapsed >= 60.0:
				self.snooze_stage = 1
			else:
				self.snooze_stage = 0
			self.last_ring_ts = now_ts
			return self._build_stage_event(self.snooze_stage, is_first=False)
		if self.last_triggered_date == today_str:
			return None
		if dt.hour == self.hour and dt.minute == self.minute:
			self.ringing = True
			self.snooze_stage = 0
			self.ring_started_ts = now_ts
			self.action_cursor = 0
			self.last_triggered_date = today_str
			self.last_ring_ts = now_ts
			return self._build_stage_event(0, is_first=True)
		return None

	def _build_stage_event(self, stage: int, is_first: bool = False) -> Dict[str, Any]:
		pool = ALARM_STAGE_ACTIONS.get(stage, ALARM_STAGE_ACTIONS[0])
		cue, spot, text = pool[self.action_cursor % len(pool)]
		self.action_cursor += 1
		if is_first:
			text = _("早安！鬧鐘 {time} 到了。{act}").format(time=self.format_time(), act=text)
		event_names = ("alarm_ring", "alarm_face_step", "alarm_urgent_meow")
		return {
			"event": event_names[min(2, max(0, stage))],
			"stage": stage,
			"cue": cue,
			"spot": spot,
			"narration": text,
		}

	def dismiss(self) -> bool:
		"""主人按「我起床了」安撫貓咪並解除鬧鐘。"""
		was_ringing = self.ringing
		self.ringing = False
		self.snooze_stage = 0
		self.ring_started_ts = 0.0
		self.action_cursor = 0
		return was_ringing

	def to_dict(self) -> Dict[str, Any]:
		return {
			"enabled": self.enabled,
			"hour": self.hour,
			"minute": self.minute,
			"ringing": self.ringing,
			"snooze_stage": self.snooze_stage,
			"ring_started_ts": self.ring_started_ts,
			"action_cursor": self.action_cursor,
			"last_triggered_date": self.last_triggered_date,
			"last_ring_ts": self.last_ring_ts,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "AlarmState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			enabled=bool(data.get("enabled", False)),
			hour=max(0, min(23, int(data.get("hour", 7) or 7))),
			minute=max(0, min(59, int(data.get("minute", 30) or 30))),
			ringing=bool(data.get("ringing", False)),
			snooze_stage=max(0, min(2, int(data.get("snooze_stage", 0) or 0))),
			ring_started_ts=float(data.get("ring_started_ts", 0.0) or 0.0),
			action_cursor=max(0, int(data.get("action_cursor", 0) or 0)),
			last_triggered_date=str(data.get("last_triggered_date") or ""),
			last_ring_ts=float(data.get("last_ring_ts", 0.0) or 0.0),
		)


@dataclass
class DeliveryBoxState:
	"""網購紙箱系統：每週隨機有包裹送到，空紙箱永遠比貴玩具更受貓咪歡迎。"""

	active_box: bool = False
	box_name: str = ""
	box_durability: int = 0
	last_delivery_date: str = ""
	total_delivered: int = 0

	def deliver_if_due(self, today: datetime.date, rng: random.Random) -> Optional[Dict[str, Any]]:
		"""每週（距上次 7 天以上）有機會收到新網購包裹。"""
		if self.last_delivery_date:
			try:
				last_d = datetime.date.fromisoformat(self.last_delivery_date)
				if (today - last_d).days < 7:
					return None
			except ValueError:
				pass
		if rng.random() > 0.65:
			return None
		box_types = (
			_("超寬敞雙層瓦楞紙箱"),
			_("剛剛好塞滿牠的零食包裹箱"),
			_("高牆堡壘型貓咪紙箱"),
			_("帶氣泡紙的神秘網購箱"),
		)
		self.active_box = True
		self.box_name = rng.choice(box_types)
		self.box_durability = 100
		self.last_delivery_date = today.isoformat()
		self.total_delivered += 1
		return {
			"event": "delivery_box_arrived",
			"cue": "box_rustle",
			"spot": CARDBOARD_SPOT,
			"box_name": self.box_name,
			"narration": _("叮咚！網購包裹送到囉，你拆出了一個「{box}」。牠眼睛發亮，立刻放棄昂貴玩具衝進空紙箱裡！").format(box=self.box_name),
		}

	def play_in_box(self) -> Dict[str, Any]:
		"""讓貓咪進紙箱踩踏翻滾，紙箱會隨次數慢慢磨損。"""
		if not self.active_box:
			return {
				"has_box": False,
				"narration": _("目前家裡沒有新的空紙箱，等下一件網購包裹送到吧！"),
			}
		self.box_durability = max(0, self.box_durability - 20)
		if self.box_durability <= 0:
			old_name = self.box_name
			self.active_box = False
			self.box_name = ""
			return {
				"has_box": True,
				"broken": True,
				"cue": "box_rustle",
				"narration": _("「{box}」被牠抓咬到光榮退役扁掉了！牠還一臉依依不捨地坐在紙板上。").format(box=old_name),
			}
		return {
			"has_box": True,
			"broken": False,
			"cue": "box_rustle",
			"narration": _("「沙沙、喀嚓！」牠幸福地窩在「{box}」裡面打滾，耐久還剩 {pct}%。").format(
				box=self.box_name,
				pct=self.box_durability,
			),
		}

	def to_dict(self) -> Dict[str, Any]:
		return {
			"active_box": self.active_box,
			"box_name": self.box_name,
			"box_durability": self.box_durability,
			"last_delivery_date": self.last_delivery_date,
			"total_delivered": self.total_delivered,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "DeliveryBoxState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			active_box=bool(data.get("active_box", False)),
			box_name=str(data.get("box_name") or ""),
			box_durability=max(0, min(100, int(data.get("box_durability", 0) or 0))),
			last_delivery_date=str(data.get("last_delivery_date") or ""),
			total_delivered=max(0, int(data.get("total_delivered", 0) or 0)),
		)


@dataclass
class SeasonFestivalState:
	"""季節與節日互動狀態：聖誕樹掉鈴鐺、過年鞭炮躲藏、冬天筆電散熱口取暖。"""

	christmas_ornaments_dropped: int = 0
	ornament_under_bed: bool = False
	scared_by_firecrackers: bool = False
	firecracker_calm_ts: float = 0.0
	vent_warming_active: bool = False

	def trigger_festival_event(
		self,
		today: datetime.date,
		cpu_load_pct: float,
		now_ts: float,
		rng: random.Random,
	) -> Optional[Dict[str, Any]]:
		"""依目前季節／節日與電腦 CPU 負載產生真實季節反應。"""
		season, festival = detect_season_and_festival(today)
		if festival == "christmas" and rng.random() < 0.55:
			self.christmas_ornaments_dropped += 1
			self.ornament_under_bed = True
			return {
				"event": "christmas_tree_bell",
				"cue": "christmas_bell_roll",
				"spot": BED_UNDER_SPOT,
				"narration": _("叮鈴鈴——「咚！」牠偷偷爬上聖誕樹，把一顆鈴鐺扯下來，一路滾到床底下去了！"),
			}
		if festival == "lunar_new_year" and rng.random() < 0.50:
			self.scared_by_firecrackers = True
			self.firecracker_calm_ts = now_ts + 120.0
			return {
				"event": "firecracker_hide",
				"cue": "firecracker_pop",
				"spot": BED_UNDER_SPOT,
				"narration": _("窗外「砰、噼哩啪啦！」放起過年鞭炮，牠耳朵瞬間飛機耳，嗖一聲鑽進床底下發抖，快安撫牠！"),
			}
		if season == "winter" and cpu_load_pct >= 45.0:
			self.vent_warming_active = True
			return {
				"event": "winter_pc_vent_warm",
				"cue": "purr_soft",
				"spot": PC_VENT_SPOT,
				"narration": _("外面好冷，電腦 CPU 現在忙到 {cpu}% 熱呼呼的，牠立刻窩到散熱口旁烤暖暖、滿足地呼嚕起來。").format(
					cpu=int(round(cpu_load_pct)),
				),
			}
		self.vent_warming_active = False
		return None

	def retrieve_ornament(self) -> bool:
		"""幫貓咪把滾到床底的聖誕鈴鐺撿回來。"""
		had = self.ornament_under_bed
		self.ornament_under_bed = False
		return had

	def calm_from_firecrackers(self) -> bool:
		"""安撫被過年鞭炮嚇到的貓咪。"""
		was = self.scared_by_firecrackers
		self.scared_by_firecrackers = False
		return was

	def to_dict(self) -> Dict[str, Any]:
		return {
			"christmas_ornaments_dropped": self.christmas_ornaments_dropped,
			"ornament_under_bed": self.ornament_under_bed,
			"scared_by_firecrackers": self.scared_by_firecrackers,
			"firecracker_calm_ts": self.firecracker_calm_ts,
			"vent_warming_active": self.vent_warming_active,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SeasonFestivalState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			christmas_ornaments_dropped=max(0, int(data.get("christmas_ornaments_dropped", 0) or 0)),
			ornament_under_bed=bool(data.get("ornament_under_bed", False)),
			scared_by_firecrackers=bool(data.get("scared_by_firecrackers", False)),
			firecracker_calm_ts=float(data.get("firecracker_calm_ts", 0.0) or 0.0),
			vent_warming_active=bool(data.get("vent_warming_active", False)),
		)


# 初到新家四種個性化反應風格：依貓咪先天性格決定剛回家時怎麼面對新環境
NEW_HOME_STYLES: Dict[str, Dict[str, Any]] = {
	"social_explorer": {
		"label": _("社牛探索型"),
		"initial_trust": 100,
		"spot": LAP_SPOT,
		"arrival_cue": "trill_greet",
		"arrival_note": _("牠一落地就尾巴高高翹起、把整個家巡視一圈，還直接走過來蹭你的手，完全沒在怕的！"),
		"startup_cue": "startup_run_greet",
		"startup_note": _("NVDA 啟動了，自來熟的{name}立刻小跑步衝過來聞聞你的手！"),
	},
	"cautious_curious": {
		"label": _("謹慎好奇型"),
		"initial_trust": 45,
		"spot": CARDBOARD_SPOT,
		"arrival_cue": "ear_twitch",
		"arrival_note": _("牠先鑽進紙箱旁邊偷偷探頭打量你，耳朵動來動去，看起來既緊張又好奇。"),
		"startup_cue": "ear_twitch",
		"startup_note": _("NVDA 啟動了，好奇的{name}在紙箱邊探出半顆頭觀察你。"),
		"early_trust_note": _("牠從紙箱後面偷偷聞了聞你的手指（信任度 {pct}%），再多陪牠一下就敢出來囉。"),
		"mid_trust_note": _("牠已經敢離開紙箱慢慢走近你了（信任度 {pct}%），尾巴輕輕勾了一下。"),
	},
	"spicy_tsundere": {
		"label": _("警戒傲嬌型"),
		"initial_trust": 20,
		"spot": WALL_CORNER_SPOT,
		"arrival_cue": "hiss_nip",
		"arrival_note": _("牠一進門就縮到角落盯著你「唔……」，一副『你別太靠近我喔，我還在觀察你』的傲嬌架勢。"),
		"startup_cue": "tail_thump",
		"startup_note": _("NVDA 啟動了，傲嬌的{name}在角落甩了甩尾巴，裝作沒看見你其實一直在偷瞄。"),
		"early_trust_note": _("牠耳朵微微向後轉、但沒躲遠（信任度 {pct}%），好像慢慢接受這個家了。"),
		"mid_trust_note": _("牠難得沒有背對你，還主動打了一個小小哈欠（信任度 {pct}%）。"),
	},
	"shy_hider": {
		"label": _("害羞躲藏型"),
		"initial_trust": 0,
		"spot": BED_UNDER_SPOT,
		"arrival_cue": "step_soft",
		"arrival_note": _("牠一踏進新家就緊張地鑽進床底下，只露出一雙亮晶晶的小眼睛偷偷看著你，需要慢慢建立信任。"),
		"startup_cue": "step_soft",
		"startup_note": _("NVDA 啟動了，害羞的{name}還在床底下探頭偷偷看你。"),
		"early_trust_note": _("牠還在適應新家，躲在床底下偷偷觀察你（信任度 {pct}%）。多陪陪牠吧！"),
		"mid_trust_note": _("牠對新家越來越安心了（信任度 {pct}%），已經敢從床底探出頭聞你的手囉。"),
	},
}


def classify_new_home_style(tsundere: float, playful: float, clingy: float) -> str:
	"""依貓咪天生性格數值決定剛到新家的反應風格。"""
	if clingy >= 0.65 or (playful >= 0.72 and tsundere < 0.45):
		return "social_explorer"
	if tsundere >= 0.65:
		return "spicy_tsundere"
	if playful >= 0.48 or clingy >= 0.45:
		return "cautious_curious"
	return "shy_hider"


@dataclass
class NewHomeState:
	"""初到新家適應期：每隻貓依自己個性有不同反應，絕不固定一種躲床底。"""

	active: bool = False
	style: str = "shy_hider"
	trust_score: int = 0
	graduated: bool = False

	def start_if_new(self, tsundere: float = 0.5, playful: float = 0.5, clingy: float = 0.5) -> str:
		"""全新領養時依貓咪個性決定初始適應風格，並回傳一段專屬的見面反應文字。"""
		self.style = classify_new_home_style(tsundere, playful, clingy)
		spec = NEW_HOME_STYLES[self.style]
		self.trust_score = int(spec["initial_trust"])
		if self.trust_score >= 100:
			self.active = False
			self.graduated = True
		else:
			self.active = True
			self.graduated = False
		return str(spec["arrival_note"])

	def get_style_label(self) -> str:
		return str(NEW_HOME_STYLES.get(self.style, NEW_HOME_STYLES["shy_hider"])["label"])

	def build_trust(self, amount: int) -> Optional[str]:
		"""溫柔互動時依風格累積信任值，滿 100 正式畢業、放心在房間活動。"""
		if not self.active or self.graduated:
			return None
		spec = NEW_HOME_STYLES.get(self.style, NEW_HOME_STYLES["shy_hider"])
		self.trust_score = min(100, self.trust_score + max(1, int(amount)))
		if self.trust_score >= 100:
			self.active = False
			self.graduated = True
			return _("牠終於完全信任這個新家了！主動走過來蹭蹭你的手。")
		if self.trust_score >= 50:
			tmpl = str(spec.get("mid_trust_note") or _("牠對新家越來越安心了（信任度 {pct}%）。"))
			return tmpl.format(pct=self.trust_score)
		tmpl = str(spec.get("early_trust_note") or _("牠還在適應新家（信任度 {pct}%）。多陪陪牠吧！"))
		return tmpl.format(pct=self.trust_score)

	def to_dict(self) -> Dict[str, Any]:
		return {
			"active": self.active,
			"style": self.style,
			"trust_score": self.trust_score,
			"graduated": self.graduated,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "NewHomeState":
		if not isinstance(data, dict):
			return cls()
		raw_style = str(data.get("style") or "shy_hider")
		if raw_style not in NEW_HOME_STYLES:
			raw_style = "shy_hider"
		return cls(
			active=bool(data.get("active", False)),
			style=raw_style,
			trust_score=max(0, min(100, int(data.get("trust_score", 0) or 0))),
			graduated=bool(data.get("graduated", False)),
		)


@dataclass
class SecondCatState:
	"""第二隻貓咪室友：擁有真實 3D 房間座標與雙貓感情值，從保持距離一路演化到一起呼嚕睡覺。"""

	adopted: bool = False
	name: str = ""
	current_spot: str = WINDOW_SILL_SPOT
	mood: int = 75
	bond: int = 10  # 雙貓感情值 0～100：0～34 警戒保持距離、35～69 搶紙箱追打、70～100 一起互舔呼嚕
	adopted_date: str = ""

	def adopt(self, name: str, date_str: str) -> None:
		clean = (name or "").strip() or DEFAULT_SECOND_CAT_NAMES[0]
		self.adopted = True
		self.name = clean[:12]
		self.current_spot = WINDOW_SILL_SPOT
		self.mood = 80
		self.bond = 10
		self.adopted_date = date_str

	def get_relationship_stage(self) -> str:
		"""依雙貓感情值回傳目前關係階段白話名稱。"""
		if self.bond >= 70:
			return _("黏在一起的好麻吉")
		if self.bond >= 35:
			return _("愛搶紙箱又愛互追的損友")
		return _("還在保持距離互相觀察")

	def interact_with_main(self, main_name: str, rng: random.Random) -> Dict[str, Any]:
		"""依雙貓感情值觸發不同階段的 3D 雙聲源互動，並自然升溫彼此感情。"""
		second = self.name or _("新室友")
		self.current_spot = rng.choice((WINDOW_SILL_SPOT, CARDBOARD_SPOT, WALL_CORNER_SPOT, DOOR_SPOT))
		self.bond = min(100, self.bond + rng.randint(4, 8))
		if self.bond < 35:
			event_id, cue, tmpl = (
				"duo_observe",
				"ear_twitch",
				_("{main}在左邊看著，{second}在另一頭耳朵動來動去，兩隻貓保持安全距離偷偷觀察彼此（感情 {bond}%）。"),
			)
		elif self.bond < 70:
			event_id, cue, tmpl = rng.choice((
				(
					"duo_jealous",
					"duo_meow_duet",
					_("{second}想搶紙箱，{main}立刻發出醋意滿滿的「唔喵！」兩隻貓你來我往爭寵（感情 {bond}%）。"),
				),
				(
					"duo_chase",
					"zoomies_run",
					_("砰咚！{main}和{second}在房間裡一前一後追打，左邊衝到右邊又彈回紙箱（感情 {bond}%）！"),
				),
			))
		else:
			event_id, cue, tmpl = (
				"duo_groom",
				"purr_soft",
				_("{main}和{second}窩在一起互相舔毛，左右耳同時傳出暖暖的呼嚕合奏（感情 {bond}%）。"),
			)
		return {
			"event": event_id,
			"cue": cue,
			"spot": self.current_spot,
			"bond": self.bond,
			"stage": self.get_relationship_stage(),
			"narration": tmpl.format(main=main_name, second=second, bond=self.bond),
		}

	def to_dict(self) -> Dict[str, Any]:
		return {
			"adopted": self.adopted,
			"name": self.name,
			"current_spot": self.current_spot,
			"mood": self.mood,
			"bond": self.bond,
			"adopted_date": self.adopted_date,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SecondCatState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			adopted=bool(data.get("adopted", False)),
			name=str(data.get("name") or ""),
			current_spot=str(data.get("current_spot") or WINDOW_SILL_SPOT),
			mood=max(0, min(100, int(data.get("mood", 75) or 75))),
			bond=max(0, min(100, int(data.get("bond", 10) or 10))),
			adopted_date=str(data.get("adopted_date") or ""),
		)


@dataclass
class VisitingCatState:
	"""貓咪作客：朋友匯出的貓咪檔案可來家裡玩一整天（24 小時）。"""

	active: bool = False
	guest_name: str = ""
	guest_breed: str = ""
	owner_note: str = ""
	visit_until_ts: float = 0.0

	def is_visiting(self, now_ts: float) -> bool:
		if not self.active:
			return False
		if now_ts >= self.visit_until_ts:
			self.active = False
			return False
		return True

	def start_visit(self, payload: Dict[str, Any], now_ts: float, duration_sec: float = 86400.0) -> Tuple[bool, str]:
		"""從匯入的作客檔案啟動一日作客。"""
		if not isinstance(payload, dict) or not payload.get("cat_name"):
			return False, _("作客檔案格式不正確，找不到貓咪名字。")
		self.active = True
		self.guest_name = str(payload.get("cat_name"))[:16]
		self.guest_breed = str(payload.get("breed_label") or _("神秘品種"))[:20]
		self.owner_note = str(payload.get("note") or "")[:60]
		self.visit_until_ts = now_ts + duration_sec
		return True, _("歡迎朋友的貓「{name}（{breed}）」來家裡作客一天！兩隻貓正在好奇地互相聞鼻子。").format(
			name=self.guest_name,
			breed=self.guest_breed,
		)

	def to_dict(self) -> Dict[str, Any]:
		return {
			"active": self.active,
			"guest_name": self.guest_name,
			"guest_breed": self.guest_breed,
			"owner_note": self.owner_note,
			"visit_until_ts": self.visit_until_ts,
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "VisitingCatState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			active=bool(data.get("active", False)),
			guest_name=str(data.get("guest_name") or ""),
			guest_breed=str(data.get("guest_breed") or ""),
			owner_note=str(data.get("owner_note") or ""),
			visit_until_ts=float(data.get("visit_until_ts", 0.0) or 0.0),
		)


@dataclass
class LifeFeaturesState:
	"""統整 22 項新功能的持久化容器，掛載在存檔頂層鍵 ``life`` 下。"""

	litter: LitterBoxState = field(default_factory=LitterBoxState)
	hairball: HairballState = field(default_factory=HairballState)
	album: SoundAlbum = field(default_factory=SoundAlbum)
	alarm: AlarmState = field(default_factory=AlarmState)
	delivery: DeliveryBoxState = field(default_factory=DeliveryBoxState)
	season: SeasonFestivalState = field(default_factory=SeasonFestivalState)
	new_home: NewHomeState = field(default_factory=NewHomeState)
	second_cat: SecondCatState = field(default_factory=SecondCatState)
	visiting: VisitingCatState = field(default_factory=VisitingCatState)

	# 短期互動與感官狀態
	seat_stolen: bool = False
	vet_carrier_out: bool = False
	vet_hide_spot: str = ""
	vet_protected_until_ts: float = 0.0  # 看獸醫打預防針後的 30 天健康保護期
	vet_visits_done: int = 0
	neighbor_present: bool = False
	neighbor_name: str = ""
	dreaming_active: bool = False
	dream_summary: str = ""
	ghost_corner_active: bool = False
	# 成長里程碑（幼貓跳高失敗／滿 14 天第一次跳上高書架）
	adult_jump_milestone_done: bool = False
	# 街區戰利品圖鑑與可用庫存（記錄從哪些真實店家帶回哪些收藏）
	loot_codex: List[str] = field(default_factory=list)
	loot_inventory: List[str] = field(default_factory=list)

	# 設定開關
	aging_enabled: bool = False
	meeting_camera_mischief: bool = True
	sedentary_reminder_enabled: bool = True
	sedentary_threshold_min: int = 50
	auto_update_enabled: bool = True
	last_update_check_date: str = ""
	last_water_nudge_ts: float = 0.0
	last_sleep_nudge_ts: float = 0.0
	last_stolen_water_ts: float = 0.0
	last_neighbor_ts: float = 0.0
	last_ghost_ts: float = 0.0
	last_dream_ts: float = 0.0
	active_session_start_ts: float = 0.0
	last_user_activity_ts: float = 0.0
	# 外出遊蕩狀態：貓不在家時，家裡絕對不會出現任何貓的聲音
	wander_until_ts: float = 0.0
	wander_started_ts: float = 0.0
	wander_destination: str = ""
	wander_category: str = "park"
	wander_is_real_map: bool = False
	wander_trip_count: int = 0
	wander_daily_date: str = ""
	wander_daily_count: int = 0
	wander_timeline: List[Dict[str, Any]] = field(default_factory=list)
	wander_loot_history: List[str] = field(default_factory=list)
	# 背景自動事件冷卻時間戳
	last_delivery_check_ts: float = 0.0
	last_seat_steal_ts: float = 0.0
	last_auto_litter_ts: float = 0.0
	# 各背景事件的下一次隨機觸發時間戳（取代每秒抽骰子；生病／不適類間隔最長、機率最低）
	next_event_ts: Dict[str, float] = field(default_factory=dict)

	def get_today_wander_count(self, today_str: str) -> int:
		"""取得今天已經自動或外出遊蕩幾次（跨日自動歸零）。"""
		if self.wander_daily_date != today_str:
			return 0
		return self.wander_daily_count

	def record_wander_trip_today(self, today_str: str) -> None:
		"""累加今天的遊蕩次數，確保一天最多只出門 3 次。"""
		if self.wander_daily_date != today_str:
			self.wander_daily_date = today_str
			self.wander_daily_count = 0
		self.wander_daily_count += 1
		self.wander_trip_count += 1

	def is_wandering_out(self, now_ts: float) -> bool:
		"""判斷貓咪此刻是否正在外面遊蕩還沒回家。"""
		return self.wander_until_ts > 0.0 and now_ts < self.wander_until_ts

	def get_life_stage(self, companionship_days: int) -> str:
		"""依陪伴天數決定成長階段；關閉老年模式時會永遠停留在活力滿滿的成貓。"""
		if companionship_days < 14:
			return "kitten"
		if self.aging_enabled and companionship_days >= 180:
			return "senior"
		return "adult"

	def get_life_stage_spec(self, companionship_days: int) -> Dict[str, Any]:
		"""回傳目前生命階段的稱呼與音高／速度／跳躍力乘數。"""
		stage_id = self.get_life_stage(companionship_days)
		spec = dict(LIFE_STAGE_SPECS[stage_id])
		spec["stage_id"] = stage_id
		return spec

	def to_dict(self) -> Dict[str, Any]:
		return {
			"litter": self.litter.to_dict(),
			"hairball": self.hairball.to_dict(),
			"album": self.album.to_dict(),
			"alarm": self.alarm.to_dict(),
			"delivery": self.delivery.to_dict(),
			"season": self.season.to_dict(),
			"new_home": self.new_home.to_dict(),
			"second_cat": self.second_cat.to_dict(),
			"visiting": self.visiting.to_dict(),
			"seat_stolen": self.seat_stolen,
			"vet_carrier_out": self.vet_carrier_out,
			"vet_hide_spot": self.vet_hide_spot,
			"vet_protected_until_ts": self.vet_protected_until_ts,
			"vet_visits_done": self.vet_visits_done,
			"neighbor_present": self.neighbor_present,
			"neighbor_name": self.neighbor_name,
			"dreaming_active": self.dreaming_active,
			"dream_summary": self.dream_summary,
			"ghost_corner_active": self.ghost_corner_active,
			"adult_jump_milestone_done": self.adult_jump_milestone_done,
			"loot_codex": list(self.loot_codex[-80:]),
			"loot_inventory": list(self.loot_inventory[-30:]),
			"aging_enabled": self.aging_enabled,
			"meeting_camera_mischief": self.meeting_camera_mischief,
			"sedentary_reminder_enabled": self.sedentary_reminder_enabled,
			"sedentary_threshold_min": self.sedentary_threshold_min,
			"auto_update_enabled": self.auto_update_enabled,
			"last_update_check_date": self.last_update_check_date,
			"last_water_nudge_ts": self.last_water_nudge_ts,
			"last_sleep_nudge_ts": self.last_sleep_nudge_ts,
			"last_stolen_water_ts": self.last_stolen_water_ts,
			"last_neighbor_ts": self.last_neighbor_ts,
			"last_ghost_ts": self.last_ghost_ts,
			"last_dream_ts": self.last_dream_ts,
			"active_session_start_ts": self.active_session_start_ts,
			"last_user_activity_ts": self.last_user_activity_ts,
			"wander_until_ts": self.wander_until_ts,
			"wander_started_ts": self.wander_started_ts,
			"wander_destination": self.wander_destination,
			"wander_category": self.wander_category,
			"wander_is_real_map": self.wander_is_real_map,
			"wander_trip_count": self.wander_trip_count,
			"wander_daily_date": self.wander_daily_date,
			"wander_daily_count": self.wander_daily_count,
			"wander_timeline": list(self.wander_timeline[-10:]),
			"wander_loot_history": list(self.wander_loot_history[-40:]),
			"last_delivery_check_ts": self.last_delivery_check_ts,
			"last_seat_steal_ts": self.last_seat_steal_ts,
			"last_auto_litter_ts": self.last_auto_litter_ts,
			"next_event_ts": {str(k): float(v) for k, v in self.next_event_ts.items()},
		}

	@classmethod
	def from_dict(cls, data: Optional[Dict[str, Any]]) -> "LifeFeaturesState":
		if not isinstance(data, dict):
			return cls()
		return cls(
			litter=LitterBoxState.from_dict(data.get("litter")),
			hairball=HairballState.from_dict(data.get("hairball")),
			album=SoundAlbum.from_dict(data.get("album")),
			alarm=AlarmState.from_dict(data.get("alarm")),
			delivery=DeliveryBoxState.from_dict(data.get("delivery")),
			season=SeasonFestivalState.from_dict(data.get("season")),
			new_home=NewHomeState.from_dict(data.get("new_home")),
			second_cat=SecondCatState.from_dict(data.get("second_cat")),
			visiting=VisitingCatState.from_dict(data.get("visiting")),
			seat_stolen=bool(data.get("seat_stolen", False)),
			vet_carrier_out=bool(data.get("vet_carrier_out", False)),
			vet_hide_spot=str(data.get("vet_hide_spot") or ""),
			vet_protected_until_ts=float(data.get("vet_protected_until_ts", 0.0) or 0.0),
			vet_visits_done=max(0, int(data.get("vet_visits_done", 0) or 0)),
			neighbor_present=bool(data.get("neighbor_present", False)),
			neighbor_name=str(data.get("neighbor_name") or ""),
			dreaming_active=bool(data.get("dreaming_active", False)),
			dream_summary=str(data.get("dream_summary") or ""),
			ghost_corner_active=bool(data.get("ghost_corner_active", False)),
			adult_jump_milestone_done=bool(data.get("adult_jump_milestone_done", False)),
			loot_codex=[str(x) for x in (data.get("loot_codex") or []) if isinstance(x, str)][-80:],
			loot_inventory=[str(x) for x in (data.get("loot_inventory") or []) if isinstance(x, str)][-30:],
			aging_enabled=bool(data.get("aging_enabled", False)),
			meeting_camera_mischief=bool(data.get("meeting_camera_mischief", True)),
			sedentary_reminder_enabled=bool(data.get("sedentary_reminder_enabled", True)),
			sedentary_threshold_min=max(15, min(180, int(data.get("sedentary_threshold_min", 50) or 50))),
			auto_update_enabled=bool(data.get("auto_update_enabled", True)),
			last_update_check_date=str(data.get("last_update_check_date") or ""),
			last_water_nudge_ts=float(data.get("last_water_nudge_ts", 0.0) or 0.0),
			last_sleep_nudge_ts=float(data.get("last_sleep_nudge_ts", 0.0) or 0.0),
			last_stolen_water_ts=float(data.get("last_stolen_water_ts", 0.0) or 0.0),
			last_neighbor_ts=float(data.get("last_neighbor_ts", 0.0) or 0.0),
			last_ghost_ts=float(data.get("last_ghost_ts", 0.0) or 0.0),
			last_dream_ts=float(data.get("last_dream_ts", 0.0) or 0.0),
			active_session_start_ts=float(data.get("active_session_start_ts", 0.0) or 0.0),
			last_user_activity_ts=float(data.get("last_user_activity_ts", 0.0) or 0.0),
			wander_until_ts=float(data.get("wander_until_ts", 0.0) or 0.0),
			wander_started_ts=float(data.get("wander_started_ts", 0.0) or 0.0),
			wander_destination=str(data.get("wander_destination") or ""),
			wander_category=str(data.get("wander_category") or "park"),
			wander_is_real_map=bool(data.get("wander_is_real_map", False)),
			wander_trip_count=max(0, int(data.get("wander_trip_count", 0) or 0)),
			wander_daily_date=str(data.get("wander_daily_date") or ""),
			wander_daily_count=max(0, int(data.get("wander_daily_count", 0) or 0)),
			wander_timeline=[x for x in (data.get("wander_timeline") or []) if isinstance(x, dict)][-10:],
			wander_loot_history=[str(x) for x in (data.get("wander_loot_history") or []) if isinstance(x, str)][-40:],
			last_delivery_check_ts=float(data.get("last_delivery_check_ts", 0.0) or 0.0),
			last_seat_steal_ts=float(data.get("last_seat_steal_ts", 0.0) or 0.0),
			last_auto_litter_ts=float(data.get("last_auto_litter_ts", 0.0) or 0.0),
			next_event_ts={
				str(k): float(v)
				for k, v in (data.get("next_event_ts") or {}).items()
				if isinstance(v, (int, float))
			},
		)


def evaluate_slow_blink(affinity: int, cat_name: str, rng: random.Random) -> Dict[str, Any]:
	"""慢眨眼互動：親密度越高，貓咪越容易溫柔地慢眨回來。"""
	if affinity >= 60:
		chance = 0.90
	elif affinity >= 35:
		chance = 0.55
	else:
		chance = 0.25
	reciprocated = rng.random() < chance
	if reciprocated:
		return {
			"reciprocated": True,
			"affinity_delta": 3,
			"mood_delta": 5,
			"cue": "purr_soft",
			"narration": _("你慢慢閉上眼睛再張開，{name}看了你一眼，也溫柔地慢慢眨回來、輕輕呼嚕了一聲。").format(name=cat_name),
		}
	return {
		"reciprocated": False,
		"affinity_delta": 1,
		"mood_delta": 1,
		"cue": "ear_twitch",
		"narration": _("你對{name}慢慢眨了眨眼，牠只是歪著頭轉了轉耳朵，裝作高冷的樣子。").format(name=cat_name),
	}


def classify_system_sound_event(source: str, text: str, app_name: str = "") -> str:
	"""把系統通知或彈窗分類為 ``error``（嚇跳瞪你）、``notification``（轉耳朵）或 ``ignore``。"""
	combined = f"{source} {text} {app_name}".lower()
	error_keywords = ("error", "錯誤", "失敗", "例外", "exception", "critical", "停止", "warning", "警告")
	if any(kw in combined for kw in error_keywords):
		return "error"
	return "notification"


def build_startup_greeting(
	cat_name: str,
	is_new_home: bool,
	life_stage_label: str,
	new_home_style: str = "shy_hider",
) -> Tuple[str, str]:
	"""建立 NVDA 開機啟動時的迎接音效代號與白話提示（初到新家依個性不同反應）。"""
	if is_new_home:
		spec = NEW_HOME_STYLES.get(new_home_style, NEW_HOME_STYLES["shy_hider"])
		return str(spec["startup_cue"]), str(spec["startup_note"]).format(name=cat_name)
	return (
		"startup_run_greet",
		_("啪嗒啪嗒——{stage}{name}聽到你打開電腦，立刻從遠處小跑步衝過來迎接你！").format(
			stage=life_stage_label,
			name=cat_name,
		),
	)


def build_shutdown_farewell(cat_name: str) -> Tuple[str, str]:
	"""建立 NVDA 關機／結束時的道別音效代號與白話提示。"""
	return (
		"shutdown_sit_bye",
		_("{name}走到門口乖乖坐好，輕輕叫了一聲目送你下線。").format(name=cat_name),
	)


def export_visiting_profile_json(cat_name: str, breed_label: str, personality_note: str) -> str:
	"""將貓咪基本資料匯出為可分享給朋友的 JSON 字串。"""
	payload = {
		"format": "nvdaCat_visitor_v1",
		"cat_name": cat_name,
		"breed_label": breed_label,
		"note": personality_note,
		"exported_at": datetime.date.today().isoformat(),
	}
	return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_visiting_profile_json(raw_json: str) -> Optional[Dict[str, Any]]:
	"""安全解析朋友分享的作客 JSON 檔內容。"""
	try:
		data = json.loads(raw_json)
	except Exception:
		return None
	if not isinstance(data, dict) or not data.get("cat_name"):
		return None
	return data
