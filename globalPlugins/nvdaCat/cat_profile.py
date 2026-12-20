"""電子貓角色檔案、品種抽卡、聲線與禮物圖鑑定義。

這個模組負責決定每隻貓咪一出生有哪些先天特質：
1. 品種（例如橘貓貪吃、三花貓比較傲嬌、黑貓神祕黏人）。
2. 聲線（奶音幼貓、標準成貓、低沉大叔貓）。
3. 可愛的小習慣（例如半夜愛跑酷或聽到音樂會乖乖趴著）。
4. 禮物圖鑑與解鎖規則（收集禮物能開啟更多玩具、聲音與事件）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
from typing import Dict, List, Optional, Tuple
import zlib

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


@dataclass(frozen=True)
class BreedSpec:
	"""定義一個貓咪品種的基本個性偏向與被冷落時的哄騙方式。"""

	breed_id: str
	display_name: str
	description: str
	playful_bias: int
	clingy_bias: int
	tsundere_bias: int
	recovery_style: str  # "treat"（零食哄）、"pet"（安撫摸頭）或 "calm_call"（溫柔叫牠）
	talkative_bias: int = 55
	boldness_bias: int = 55
	gluttony_bias: int = 55


@dataclass(frozen=True)
class HabitSpec:
	"""定義貓咪的先天小習慣，並將它對應到大腦行為偏好與常去的房間角落。"""

	habit_id: str
	display_text: str
	intent_priors: Tuple[Tuple[str, float], ...]
	preferred_living_categories: Tuple[str, ...]
	preferred_spots: Tuple[str, ...]
	ambient_delay_mult: float = 1.0


@dataclass(frozen=True)
class VoiceProfile:
	"""定義貓咪的聲音特色，用來調整叫聲的高低音調。"""

	voice_id: str
	display_name: str
	pitch_factor: float


@dataclass(frozen=True)
class GiftItem:
	"""貓咪在房間冒險後叼回來送給你的小禮物。"""

	gift_id: str
	name: str
	short_note: str


@dataclass(frozen=True)
class UnlockRule:
	"""規定收集到哪個禮物或達到幾樣禮物時，可以解鎖新內容。"""

	unlock_id: str
	title: str
	required_gift_id: Optional[str] = None
	required_gift_count: int = 0


# 五種可抽到的貓咪品種，每種都有不同的先天個性、話癆度、膽量、貪吃度與挽回方法
BREED_CATALOG: Dict[str, BreedSpec] = {
	"orange_tabby": BreedSpec(
		breed_id="orange_tabby",
		display_name=_("貪吃大橘貓"),
		description=_("聽到零食袋聲音就會瞬間清醒，脾氣來得快去得也快。"),
		playful_bias=68,
		clingy_bias=62,
		tsundere_bias=28,
		recovery_style="treat",
		talkative_bias=72,
		boldness_bias=68,
		gluttony_bias=88,
	),
	"calico": BreedSpec(
		breed_id="calico",
		display_name=_("傲嬌三花貓"),
		description=_("平常愛理不理，但其實會偷偷躲在旁邊偷看你在做什麼。"),
		playful_bias=50,
		clingy_bias=40,
		tsundere_bias=75,
		recovery_style="calm_call",
		talkative_bias=62,
		boldness_bias=48,
		gluttony_bias=50,
	),
	"black_cat": BreedSpec(
		breed_id="black_cat",
		display_name=_("神祕小黑貓"),
		description=_("安靜又聰明，喜歡在你專心打電腦時靜靜窩在房間角落陪你。"),
		playful_bias=45,
		clingy_bias=72,
		tsundere_bias=42,
		recovery_style="pet",
		talkative_bias=34,
		boldness_bias=44,
		gluttony_bias=46,
	),
	"silver_tabby": BreedSpec(
		breed_id="silver_tabby",
		display_name=_("好動虎斑貓"),
		description=_("精力超旺盛，最喜歡在半夜於整個房間裡跑酷衝刺。"),
		playful_bias=78,
		clingy_bias=48,
		tsundere_bias=38,
		recovery_style="treat",
		talkative_bias=58,
		boldness_bias=78,
		gluttony_bias=62,
	),
	"tuxedo": BreedSpec(
		breed_id="tuxedo",
		display_name=_("紳士賓士貓"),
		description=_("有點調皮又黏人，最愛湊過來看你敲鍵盤和刪檔案。"),
		playful_bias=60,
		clingy_bias=65,
		tsundere_bias=50,
		recovery_style="pet",
		talkative_bias=76,
		boldness_bias=65,
		gluttony_bias=60,
	),
}

# 三種可隨機抽到的貓咪聲線
VOICE_CATALOG: Dict[str, VoiceProfile] = {
	"kitten": VoiceProfile(
		voice_id="kitten",
		display_name=_("奶音幼貓聲"),
		pitch_factor=1.22,
	),
	"adult": VoiceProfile(
		voice_id="adult",
		display_name=_("標準成貓聲"),
		pitch_factor=1.00,
	),
	"deep": VoiceProfile(
		voice_id="deep",
		display_name=_("低沉大叔貓聲"),
		pitch_factor=0.80,
	),
}

# 8 種結構化小習慣：前 5 句與舊版完全一致，讓舊存檔也能反查到對應的行為偏好
HABIT_CATALOG: Dict[str, HabitSpec] = {
	"typing_listener": HabitSpec(
		habit_id="typing_listener",
		display_text=_("愛偷聽你快速打字"),
		intent_priors=(("cling_quiet", 0.45), ("solicit_attention", 0.30)),
		preferred_living_categories=("pc_desk_life", "affection_clingy"),
		preferred_spots=("desk_left", "desk_right", "lap"),
		ambient_delay_mult=1.0,
	),
	"trash_explorer": HabitSpec(
		habit_id="trash_explorer",
		display_text=_("喜歡躲在垃圾桶旁邊"),
		intent_priors=(("patrol_room", 0.55), ("solo_play", 0.35)),
		preferred_living_categories=("pc_desk_life", "play_explore"),
		preferred_spots=("cardboard_box", "desk_left"),
		ambient_delay_mult=0.98,
	),
	"midnight_sprinter": HabitSpec(
		habit_id="midnight_sprinter",
		display_text=_("半夜特別愛在房間衝刺"),
		intent_priors=(("solo_play", 0.50), ("mischief_test", 0.30)),
		preferred_living_categories=("play_explore", "clumsy_cute"),
		preferred_spots=("scratch_post", "desk_left"),
		ambient_delay_mult=0.92,
	),
	"music_lounger": HabitSpec(
		habit_id="music_lounger",
		display_text=_("聽到音樂或影片會乖乖趴著"),
		intent_priors=(("deep_nap", 0.45), ("groom_relax", 0.45)),
		preferred_living_categories=("nap_dream", "weather_time_mood"),
		preferred_spots=("lap", "cardboard_box"),
		ambient_delay_mult=1.08,
	),
	"stretch_sigher": HabitSpec(
		habit_id="stretch_sigher",
		display_text=_("睡醒一定要先伸懶腰嘆一口氣"),
		intent_priors=(("groom_relax", 0.50), ("warm_spot", 0.40)),
		preferred_living_categories=("nap_dream", "clumsy_cute"),
		preferred_spots=("window_sill", "pc_vent"),
		ambient_delay_mult=1.04,
	),
	"window_guard": HabitSpec(
		habit_id="window_guard",
		display_text=_("超愛蹲在窗台當保全看小鳥"),
		intent_priors=(("window_stalk", 0.70), ("patrol_room", 0.30)),
		preferred_living_categories=("window_outside",),
		preferred_spots=("window_sill",),
		ambient_delay_mult=0.98,
	),
	"box_hermit": HabitSpec(
		habit_id="box_hermit",
		display_text=_("看到紙箱一定要整隻塞進去"),
		intent_priors=(("deep_nap", 0.40), ("patrol_room", 0.45)),
		preferred_living_categories=("play_explore", "nap_dream"),
		preferred_spots=("cardboard_box",),
		ambient_delay_mult=1.05,
	),
	"snack_radar": HabitSpec(
		habit_id="snack_radar",
		display_text=_("耳朵最尖專門偷聽開袋聲"),
		intent_priors=(("seek_food_water", 0.55), ("solicit_attention", 0.35)),
		preferred_living_categories=("food_water_daily",),
		preferred_spots=("food_bowl", "desk_right"),
		ambient_delay_mult=0.96,
	),
}

# 保留純文字 tuple 介面給既有呼叫端與測試使用
QUIRKY_HABITS: Tuple[str, ...] = tuple(spec.display_text for spec in HABIT_CATALOG.values())
HABIT_TEXT_TO_ID: Dict[str, str] = {spec.display_text: spec.habit_id for spec in HABIT_CATALOG.values()}


def resolve_habit_id(habit_id: str, quirky_habit: str) -> str:
	"""優先使用明確的 habit_id；若是舊存檔只有文字，便依文字反查對應習慣代號。"""
	if habit_id and habit_id in HABIT_CATALOG:
		return habit_id
	if quirky_habit and quirky_habit in HABIT_TEXT_TO_ID:
		return HABIT_TEXT_TO_ID[quirky_habit]
	return "typing_listener"

# 貓咪會叼回來送你的禮物清單
GIFT_CATALOG: Dict[str, GiftItem] = {
	"lost_sock": GiftItem("lost_sock", _("一隻失蹤的左腳襪子"), _("牠把襪子丟到你腳邊")),
	"crinkled_receipt": GiftItem("crinkled_receipt", _("揉爛的便利商店發票"), _("牠拍了拍這張發票")),
	"caught_bug": GiftItem("caught_bug", _("剛抓到的程式蟲子"), _("牠得意地叫了一聲")),
	"bottle_cap": GiftItem("bottle_cap", _("亮晶晶的瓶蓋"), _("瓶蓋在桌上滾了兩圈")),
	"feather_piece": GiftItem("feather_piece", _("神秘掉落的小羽毛"), _("牠用鼻子把羽毛推給你")),
	"golden_leaf": GiftItem("golden_leaf", _("陽台吹進來的乾樹葉"), _("樹葉發出沙沙的聲音")),
}

# 收集禮物後能解鎖的進階遊戲內容
UNLOCK_RULES: Tuple[UnlockRule, ...] = (
	UnlockRule("bell_wand", _("鈴鐺羽毛逗貓棒"), required_gift_count=1),
	UnlockRule("engine_purr", _("發動機級大呼嚕聲"), required_gift_id="lost_sock"),
	UnlockRule("cardboard_castle", _("秘密紙箱城堡事件"), required_gift_count=3),
	UnlockRule("midnight_concert", _("深夜呼嚕小夜曲"), required_gift_id="caught_bug"),
	UnlockRule("cat_king_badge", _("房間小霸王稱號"), required_gift_count=5),
)


# 禮物與解鎖後的可選互動參數
PRESENCE_LEVELS: Tuple[str, ...] = ("high", "normal", "low")
PRESENCE_LABELS: Dict[str, str] = {
	"high": _("黏人高存在感"),
	"normal": _("自然適中"),
	"low": _("低調安靜"),
}

PET_ZONES: Tuple[str, ...] = ("head", "chin", "back", "belly")
PET_ZONE_LABELS: Dict[str, str] = {
	"head": _("頭頂"),
	"chin": _("下巴"),
	"back": _("背上"),
	"belly": _("肚子"),
}

# 每隻貓咪最常去窩著的寶座候選位置，以及四個部位的觸覺偏好等級
FAVORITE_SPOT_POOL: Tuple[str, ...] = (
	"lap",
	"window_sill",
	"cardboard_box",
	"desk_right",
	"scratch_post",
	"pc_vent",
)
ZONE_PREFERENCE_LEVELS: Tuple[str, ...] = ("love", "like", "ticklish")
ZONE_PREFERENCE_LABELS: Dict[str, str] = {
	"love": _("超喜歡"),
	"like": _("喜歡"),
	"ticklish": _("怕癢敏感"),
}

# 房間裡貓咪常去的真實位置，包含 3D 空間座標 (左右 X, 前後 Y) 與白話地名
ROOM_SPOTS: Dict[str, Tuple[Tuple[float, float], str]] = {
	"lap": ((0.0, 0.25), _("你的腿上")),
	"desk_left": ((-0.75, 0.45), _("書桌左邊")),
	"desk_right": ((0.75, 0.45), _("書桌右邊")),
	"water_bowl": ((-2.0, -0.4), _("房間左邊的水碗旁")),
	"food_bowl": ((-2.3, -0.8), _("房間左後方的飯碗旁")),
	"litter_box": ((2.4, -2.2), _("房間右後方的貓砂盆")),
	"cardboard_box": ((1.8, -0.8), _("房間右側的秘密紙箱裡")),
	"scratch_post": ((-1.7, 1.2), _("左前方的貓抓板旁")),
	"window_sill": ((0.5, 2.2), _("前方的窗台邊")),
	"pc_vent": ((1.15, 0.95), _("電腦散熱口暖風旁")),
	"living_center": ((0.0, 1.3), _("寬敞的客廳中央")),
	"balcony": ((0.4, 2.9), _("陽光小陽台邊")),
}

# 每個房間地點對應的聲學環境：貼身清晰(intimate)、紙箱悶音(enclosed)、寬敞殘響(room_reverb)
SPOT_ACOUSTICS: Dict[str, str] = {
	"lap": "intimate",
	"desk_left": "intimate",
	"desk_right": "intimate",
	"cardboard_box": "enclosed",
	"water_bowl": "room_reverb",
	"food_bowl": "room_reverb",
	"litter_box": "room_reverb",
	"scratch_post": "room_reverb",
	"window_sill": "room_reverb",
	"pc_vent": "intimate",
	"living_center": "room_reverb",
	"balcony": "room_reverb",
}

# 5 分鐘延續情緒狀態對應的白話提示
EMOTIONAL_STATE_LABELS: Dict[str, str] = {
	"normal": "",
	"sulky": _("有點小賭氣"),
	"food_coma": _("吃飽懶洋洋"),
	"excited": _("玩嗨超興奮"),
	"cozy": _("軟綿綿超黏人"),
}


@dataclass(frozen=True)
class TrickSpec:
	"""定義一個可以慢慢教會貓咪的才藝，練熟後牠偶爾還會自己表演給你看。"""

	trick_id: str
	name: str
	description: str
	perform_cue: str
	followup_cue: Optional[str] = None


TRICK_CATALOG: Dict[str, TrickSpec] = {
	"shake_paw": TrickSpec(
		trick_id="shake_paw",
		name=_("握手"),
		description=_("伸出手手輕輕搭在你掌心。"),
		perform_cue="paw_steps",
		followup_cue="meow_happy",
	),
	"roll_over": TrickSpec(
		trick_id="roll_over",
		name=_("翻滾一圈"),
		description=_("在桌邊倒下來滾一圈露出軟肚皮。"),
		perform_cue="cardboard_rustle",
		followup_cue="purr_soft",
	),
	"high_five": TrickSpec(
		trick_id="high_five",
		name=_("擊掌"),
		description=_("站起來用肉球和你拍一下手！"),
		perform_cue="jump_desk",
		followup_cue="collar_bell",
	),
	"lap_hop": TrickSpec(
		trick_id="lap_hop",
		name=_("聽口令跳上腿"),
		description=_("聽到口令就立刻跳到你腿上呼嚕。"),
		perform_cue="jump_desk",
		followup_cue="nuzzle_purr",
	),
	"play_dead": TrickSpec(
		trick_id="play_dead",
		name=_("搞笑裝死"),
		description=_("配合倒地一動也不動，等你誇獎才偷咪一聲。"),
		perform_cue="high_jump_down",
		followup_cue="meow_lazy",
	),
}


WEATHER_MODES: Tuple[str, ...] = ("auto_season", "rainy", "cozy_winter", "sunny")
WEATHER_LABELS: Dict[str, str] = {
	"auto_season": _("跟隨季節自動變化"),
	"rainy": _("微涼下雨天（特別黏人）"),
	"cozy_winter": _("暖呼呼冬日（愛鑽腿取暖）"),
	"sunny": _("晴朗好天氣（活力滿滿）"),
}


def normalize_birthday_str(raw: str) -> str:
	"""把使用者輸入的生日整理成 MM-DD 格式（例如 05-20），格式不對就回傳空字串。"""
	clean = (raw or "").strip().replace("/", "-")
	parts = clean.split("-")
	if len(parts) != 2:
		return ""
	try:
		month = int(parts[0])
		day = int(parts[1])
		if 1 <= month <= 12 and 1 <= day <= 31:
			return f"{month:02d}-{day:02d}"
	except ValueError:
		pass
	return ""


# 貓咪睡著時會隨機呈現的真實可愛睡姿
SLEEP_POSES: Tuple[str, ...] = (
	_("縮成一顆烤焦土司"),
	_("液態融化在紙箱裡"),
	_("四腳朝天露肚皮睡死"),
	_("用小肉球遮住眼睛側睡"),
	_("把頭饋在書桌邊打呼"),
)

# 永久記錄在「成長回憶錄」裡的里程碑稱號
MILESTONE_CATALOG: Dict[str, str] = {
	"adopted": _("正式搬進電腦裡的那天"),
	"days_7": _("陪伴滿 7 天：最可靠的書桌室友"),
	"days_30": _("陪伴滿 30 天：離不開彼此的毛小孩"),
	"first_trick": _("第一次教會牠一個拿手才藝"),
	"first_hide_seek": _("第一次靠聽覺在躲貓貓抓到牠"),
	"first_catnip": _("第一次體驗撒貓薄荷微醺翻滾"),
	"first_cuddle_sleep": _("第一次抱進懷裡跟呼吸順毛睡著"),
	"wand_50": _("逗貓棒反應戰突破 50 分神手！"),
	"first_whisper": _("第一次跟咪咪分享心裡的悄悄話"),
	"first_nose_boop": _("第一次跟咪咪零距離碰碰鼻子"),
	"first_purchase": _("第一次在商店幫貓咪買新東西"),
	"first_room_expansion": _("第一次幫貓咪擴建更大的新房間"),
	"first_bath": _("第一次幫咪咪洗香香澡（它超不甘願）"),
	"perfect_stroke": _("第一次完成「完美順毛連段」"),
	"first_neighbor_friend": _("第一次跟窗外的鄰居貓隔著玻璃打招呼"),
}

# 聽覺專屬可愛配飾：戴在貓咪身上，每次移動與打招呼都會發出專屬聲音（開局素顏無配飾）
ACCESSORY_IDS: Tuple[str, ...] = ("none", "velvet_bow", "silver_bell", "wood_charm")
ACCESSORY_CATALOG: Dict[str, Tuple[str, Optional[str]]] = {
	"none": (_("無配飾（素顏小貓）"), None),
	"velvet_bow": (_("軟綿絲絨蝴蝶結（安靜無聲）"), None),
	"silver_bell": (_("小銀鈴項圈（清脆叮噹）"), "collar_bell"),
	"wood_charm": (_("原木小木球掛飾（溫潤咚咚）"), "wood_charm"),
}

# 背景活動的演出模式：預設只在背景純用 3D 聲音演戲，不唸故事旁白，最像真實貓咪
AMBIENT_NARRATION_MODES: Tuple[str, ...] = ("sound_first", "full_story")
AMBIENT_NARRATION_LABELS: Dict[str, str] = {
	"sound_first": _("純聲音演戲（背景不唸故事，最像真貓）"),
	"full_story": _("背景也唸短故事旁白"),
}

# 跨房門禁模式：決定貓咪留在桌面主房間時，能不能自己推門跑進次要視窗陪你
DOOR_MODES: Tuple[str, ...] = ("ajar", "closed")
DOOR_MODE_LABELS: Dict[str, str] = {
	"ajar": _("留門縫（貓想你時可進房）"),
	"closed": _("關上房門（免打擾，僅重大通知）"),
}

# 主房間（Windows 桌面）5 大區域共 12 個可自由擺放裝飾物件的立體方位格點：(顯示名稱, (左右X, 前後Y))
# 開局僅開放「書桌旁小角落」2 格（desk_side / under_desk），其餘格位隨商店擴建區域解鎖
ROOM_DECOR_SLOTS: Dict[str, Tuple[str, Tuple[float, float]]] = {
	"desk_side": (_("書桌旁小空位"), (1.1, 0.5)),
	"under_desk": (_("書桌下小角落"), (-0.9, -0.3)),
	"front_window": (_("正前方窗台區"), (0.0, 2.2)),
	"window_corner": (_("窗邊小角落"), (1.3, 2.0)),
	"left_wall": (_("左側牆角區"), (-2.2, 0.5)),
	"right_wall": (_("右側牆角區"), (2.2, 0.5)),
	"center_floor": (_("房間中央地板"), (0.0, 0.9)),
	"back_left": (_("左後方飲食區"), (-2.1, -1.1)),
	"back_right": (_("右後方角落區"), (2.1, -1.1)),
	"balcony_left": (_("陽台盆栽角"), (-1.8, 2.8)),
	"balcony_rail": (_("陽台欄杆眺望位"), (0.0, 3.1)),
	"balcony_mat": (_("陽台日光躺椅位"), (1.8, 2.7)),
}
ROOM_DECOR_SCAN_ORDER: Tuple[str, ...] = (
	"left_wall",
	"back_left",
	"balcony_left",
	"under_desk",
	"front_window",
	"center_floor",
	"balcony_rail",
	"desk_side",
	"window_corner",
	"right_wall",
	"back_right",
	"balcony_mat",
)


@dataclass(frozen=True)
class DecorItem:
	"""定義主房間內可自由擺設與互動的聲學裝飾物件。"""

	decor_id: str
	name: str
	description: str
	cue: str
	ambient_cue: Optional[str] = None
	acoustic_env: str = "room_reverb"
	style: str = "play"  # play / rest / cozy / ambient
	action_story: str = ""
	preferred_slots: Tuple[str, ...] = ()
	unlock_days: int = 0
	unlock_gifts: int = 0
	unlock_affinity: int = 0


# 16 種主房間聲學裝飾物件：開局只送 1 個破舊小紙箱，其餘皆可於商店購買並隨擴建擺進房間
DECOR_CATALOG: Dict[str, DecorItem] = {
	"starter_box": DecorItem(
		decor_id="starter_box",
		name=_("破舊小紙箱"),
		description=_("開局唯一免費的小小紙箱基地，磨蹭起來有溫暖悶悶的紙箱聲。"),
		cue="cardboard_rustle",
		ambient_cue="purr_soft",
		acoustic_env="enclosed",
		style="rest",
		action_story=_("{name}縮進破舊小紙箱裡蹭了兩下，傳出厚實溫暖的紙箱摩擦聲。"),
		preferred_slots=("under_desk", "desk_side"),
	),
	"mini_sisal_mat": DecorItem(
		decor_id="mini_sisal_mat",
		name=_("桌邊小劍麻抓墊"),
		description=_("剛剛好能鋪在書桌旁地板上的迷你磨爪墊，消除抓桌腳風險。"),
		cue="scratch_post",
		ambient_cue="paw_steps",
		acoustic_env="intimate",
		style="play",
		action_story=_("{name}趴在桌邊小劍麻抓墊上爽快抓了幾下磨爪子！"),
		preferred_slots=("desk_side", "under_desk"),
	),
	"bell_ball_track": DecorItem(
		decor_id="bell_ball_track",
		name=_("雙層滾動鈴鐺球軌道"),
		description=_("一拍就會繞著軌道叮噹轉圈的玩具盤。"),
		cue="ball_roll",
		ambient_cue="collar_bell",
		acoustic_env="room_reverb",
		style="play",
		action_story=_("{name}跑去撥動軌道上的鈴鐺球，球叮叮噹噹繞了好幾圈！"),
		preferred_slots=("center_floor", "left_wall"),
	),
	"cardboard_castle": DecorItem(
		decor_id="cardboard_castle",
		name=_("瓦楞紙箱雙層小城堡"),
		description=_("可以鑽進去躲起來，抓壁面會發出厚實紙箱聲。"),
		cue="cardboard_rustle",
		ambient_cue="bag_roll",
		acoustic_env="enclosed",
		style="rest",
		action_story=_("{name}鑽進瓦楞紙箱城堡裡探險，傳出悶悶的抓紙箱聲。"),
		preferred_slots=("right_wall", "back_right"),
	),
	"sisal_cat_tree": DecorItem(
		decor_id="sisal_cat_tree",
		name=_("劍麻三層貓跳台"),
		description=_("能磨爪也能從高台跳下來咚一聲的高架樹屋。"),
		cue="scratch_post",
		ambient_cue="high_jump_down",
		acoustic_env="room_reverb",
		style="play",
		action_story=_("{name}爬上貓跳台抓了兩下麻繩柱，再俐落跳回地板。"),
		preferred_slots=("left_wall", "right_wall"),
	),
	"window_hammock": DecorItem(
		decor_id="window_hammock",
		name=_("吸盤窗邊吊床"),
		description=_("掛在窗前看麻雀、聽雨滴與曬太陽的專屬觀景位。"),
		cue="chirp_ekekek",
		ambient_cue="purr_soft",
		acoustic_env="room_reverb",
		style="rest",
		action_story=_("{name}跳上窗邊吊床曬風看窗外，嘴裡還輕輕喀喀叫。"),
		preferred_slots=("front_window",),
	),
	"plush_blanket_nest": DecorItem(
		decor_id="plush_blanket_nest",
		name=_("軟綿羊羔毛小圓窩"),
		description=_("踩上去就會一直踩奶大呼嚕的暖呼呼懶骨頭。"),
		cue="knead_blanket",
		ambient_cue="purr_soft",
		acoustic_env="intimate",
		style="cozy",
		action_story=_("{name}陷進軟綿毛窩裡踩起奶來，呼嚕得像開小馬達。"),
		preferred_slots=("center_floor", "back_right"),
	),
	"ceramic_water_fountain": DecorItem(
		decor_id="ceramic_water_fountain",
		name=_("陶瓷活水循環飲水機"),
		description=_("持續發出柔和潺潺水聲，吸引貓咪常去舔水喝。"),
		cue="fountain_water",
		ambient_cue="drink_lap",
		acoustic_env="room_reverb",
		style="ambient",
		action_story=_("{name}湊到陶瓷飲水機旁聽水聲，吧唧吧唧喝了幾口涼水。"),
		preferred_slots=("back_left",),
	),
	"brass_wind_chime": DecorItem(
		decor_id="brass_wind_chime",
		name=_("窗前黃銅小風鈴"),
		description=_("微風吹過或貓咪用肉球輕拍時會清脆叮鈴響。"),
		cue="collar_bell",
		ambient_cue="pomodoro_chime",
		acoustic_env="room_reverb",
		style="ambient",
		action_story=_("{name}舉起肉球輕輕拍了一下窗前黃銅風鈴，叮鈴響得好好聽！"),
		preferred_slots=("front_window",),
		unlock_gifts=1,
	),
	"crinkle_tunnel": DecorItem(
		decor_id="crinkle_tunnel",
		name=_("響紙探險長隧道"),
		description=_("衝過去整條隧道會發出超療癒沙沙響紙聲。"),
		cue="bag_roll",
		ambient_cue="paw_dash",
		acoustic_env="enclosed",
		style="play",
		action_story=_("{name}咻一聲衝進響紙隧道裡又從另一頭鑽出來！"),
		preferred_slots=("center_floor", "left_wall"),
		unlock_days=2,
	),
	"heated_cushion": DecorItem(
		decor_id="heated_cushion",
		name=_("恆溫暖呼呼電熱墊"),
		description=_("冬天和冷氣房最搶手的溫暖寶座，趴上去秒融化。"),
		cue="purr_loud",
		ambient_cue="sleepy_sigh",
		acoustic_env="intimate",
		style="cozy",
		action_story=_("{name}整隻攤平在恆溫電熱墊上烘肚皮，發出滿足長呼嚕。"),
		preferred_slots=("back_right", "center_floor"),
		unlock_affinity=35,
	),
	"catnip_planter": DecorItem(
		decor_id="catnip_planter",
		name=_("新鮮貓草小盆栽"),
		description=_("可以偷啃葉子再翻肚磨蹭的快樂小盆栽。"),
		cue="belly_flop",
		ambient_cue="trill_greet",
		acoustic_env="room_reverb",
		style="play",
		action_story=_("{name}在貓草小盆栽旁嗅了兩下就興奮翻肚滾來滾去！"),
		preferred_slots=("front_window", "right_wall"),
		unlock_gifts=2,
	),
	"wooden_scratch_lounge": DecorItem(
		decor_id="wooden_scratch_lounge",
		name=_("原木曲線抓板沙發"),
		description=_("能邊磨爪邊窩成貴妃姿勢的原木小沙發。"),
		cue="wood_charm",
		ambient_cue="scratch_post",
		acoustic_env="room_reverb",
		style="rest",
		action_story=_("{name}在原木抓板沙發上磨完爪子就順勢饋著頭打盹。"),
		preferred_slots=("right_wall", "left_wall"),
		unlock_days=3,
		unlock_affinity=40,
	),
	"yarn_basket": DecorItem(
		decor_id="yarn_basket",
		name=_("軟綿毛線球小藤籃"),
		description=_("可以整團拖出來滾著踢著玩的可愛毛線籃。"),
		cue="tuck_blanket",
		ambient_cue="paw_dash",
		acoustic_env="room_reverb",
		style="play",
		action_story=_("{name}從藤籃裡撥出一顆軟毛線球，在地板上撲來撲去！"),
		preferred_slots=("center_floor", "back_right"),
		unlock_gifts=3,
	),
	"bamboo_balcony_mat": DecorItem(
		decor_id="bamboo_balcony_mat",
		name=_("陽台涼感竹編貓窩"),
		description=_("編織細緻又透氣的竹編小躺墊，吹著陽台微風午睡最舒服。"),
		cue="stretch_yawn",
		ambient_cue="purr_soft",
		acoustic_env="room_reverb",
		style="cozy",
		action_story=_("{name}在陽台涼感竹編貓窩上伸了個長長的懶腰，舒爽地呼嚕起來。"),
		preferred_slots=("balcony_mat", "balcony_left"),
	),
	"balcony_bird_feeder": DecorItem(
		decor_id="balcony_bird_feeder",
		name=_("陽台窗外餵鳥小木屋"),
		description=_("吸引小麻雀停在陽台欄杆旁啾啾叫，讓貓咪看得目不轉睛！"),
		cue="chirp_ekekek",
		ambient_cue="collar_bell",
		acoustic_env="room_reverb",
		style="ambient",
		action_story=_("{name}蹲在陽台餵鳥小木屋前盯著麻雀，興奮得嘴裡一直喀喀叫！"),
		preferred_slots=("balcony_rail", "balcony_left"),
	),
}

DEFAULT_UNLOCKED_DECORS: Tuple[str, ...] = (
	"starter_box",
)

DEFAULT_PLACED_DECORS: Dict[str, str] = {
	"under_desk": "starter_box",
}


# 三套常駐陪伴場景預設：一鍵切換極簡陪工、日常陪伴或黏人互動，讓所有人都能安心長駐
COMPANION_PRESETS: Tuple[str, ...] = ("minimal_work", "daily_cozy", "clingy_play")
COMPANION_PRESET_LABELS: Dict[str, str] = {
	"minimal_work": _("極簡陪工（低調安靜、不搗蛋、關上房門）"),
	"daily_cozy": _("日常陪伴（自然適中、柔和避讓、留門縫）"),
	"clingy_play": _("黏人互動（高存在感、常來撒嬌、活潑好動）"),
	"custom": _("自訂細節"),
}
COMPANION_PRESET_CONFIGS: Dict[str, Dict[str, object]] = {
	"minimal_work": {
		"presence_level": "low",
		"master_volume": 0.65,
		"ducking_ratio": 0.18,
		"keyboard_mischief_enabled": False,
		"midnight_zoomies_enabled": False,
		"room_isolation_enabled": True,
		"door_mode": "closed",
		"ambient_narration_mode": "sound_first",
		"meeting_auto_mute": True,
		"passive_vocal_cooldown_sec": 60.0,
	},
	"daily_cozy": {
		"presence_level": "normal",
		"master_volume": 0.75,
		"ducking_ratio": 0.22,
		"keyboard_mischief_enabled": False,
		"midnight_zoomies_enabled": True,
		"room_isolation_enabled": True,
		"door_mode": "ajar",
		"ambient_narration_mode": "sound_first",
		"meeting_auto_mute": True,
		"passive_vocal_cooldown_sec": 30.0,
	},
	"clingy_play": {
		"presence_level": "high",
		"master_volume": 0.85,
		"ducking_ratio": 0.28,
		"keyboard_mischief_enabled": True,
		"midnight_zoomies_enabled": True,
		"room_isolation_enabled": False,
		"door_mode": "ajar",
		"ambient_narration_mode": "sound_first",
		"meeting_auto_mute": True,
		"passive_vocal_cooldown_sec": 18.0,
	},
}


@dataclass
class UserPreferences:
	"""紀錄玩家偏好的操作選項，方便之後調整音量、存在感、常駐場景、輸出裝置與防打擾保護。"""

	narration_enabled: bool = True
	ambient_narration_mode: str = "sound_first"
	master_volume: float = 0.75
	ducking_ratio: float = 0.22
	keyboard_mischief_enabled: bool = False
	presence_level: str = "normal"
	selected_pet_zone: str = "head"
	midnight_zoomies_enabled: bool = True
	weather_mode: str = "auto_season"
	owner_birthday: str = ""
	custom_sounds_dir: str = ""
	accessory: str = "none"
	room_isolation_enabled: bool = True
	door_mode: str = "ajar"
	companion_preset: str = "daily_cozy"
	meeting_auto_mute: bool = True
	output_device: str = ""
	passive_vocal_cooldown_sec: float = 30.0
	overlay_size: str = "off"
	overlay_theme: str = "color"
	overlay_caption: bool = True


@dataclass
class CatProfile:
	"""完整保存這隻電子貓的身分資料，包含名字、品種、聲線、先天性格、喜好部位與寶座位置。"""

	name: str
	breed_id: str
	voice_id: str
	quirky_habit: str
	initial_playful: int
	initial_clingy: int
	initial_tsundere: int
	adopted_timestamp: float = 0.0
	loves_butt_pats: bool = True
	preferences: UserPreferences = field(default_factory=UserPreferences)
	habit_id: str = ""
	talkative: int = 0
	boldness: int = 0
	gluttony: int = 0
	favorite_spot: str = ""
	zone_preferences: Dict[str, str] = field(default_factory=dict)
	voice_pitch_offset: float = 0.0

	def __post_init__(self) -> None:
		"""若從舊版存檔或簡略建構式載入時缺少新欄位，依名字與品種確定性地補齊先天個性。"""
		# 用 CRC32 算出固定種子，保證同一隻舊版貓每次重新載入時都會得到一致的隱藏基因
		seed = zlib.crc32(f"{self.name}|{self.breed_id}|{self.quirky_habit}".encode("utf-8"))
		det_rng = random.Random(seed)
		breed = self.breed

		resolved_habit_id = resolve_habit_id(self.habit_id, self.quirky_habit)
		self.habit_id = resolved_habit_id
		if not self.quirky_habit:
			self.quirky_habit = HABIT_CATALOG[resolved_habit_id].display_text

		if self.talkative <= 0:
			self.talkative = _clamp_trait(breed.talkative_bias + det_rng.randint(-10, 10))
		else:
			self.talkative = _clamp_trait(int(self.talkative))

		if self.boldness <= 0:
			self.boldness = _clamp_trait(breed.boldness_bias + det_rng.randint(-10, 10))
		else:
			self.boldness = _clamp_trait(int(self.boldness))

		if self.gluttony <= 0:
			self.gluttony = _clamp_trait(breed.gluttony_bias + det_rng.randint(-10, 10))
		else:
			self.gluttony = _clamp_trait(int(self.gluttony))

		if self.favorite_spot not in ROOM_SPOTS:
			preferred = [sp for sp in self.habit_spec.preferred_spots if sp in ROOM_SPOTS]
			pool = preferred + list(FAVORITE_SPOT_POOL)
			self.favorite_spot = det_rng.choice(pool)

		self.zone_preferences = _normalize_zone_preferences(
			self.zone_preferences,
			boldness=self.boldness,
			clingy=self.initial_clingy,
			rng=det_rng,
		)

		clamped_offset = max(-0.06, min(0.06, float(self.voice_pitch_offset)))
		self.voice_pitch_offset = round(clamped_offset, 3)

	@property
	def breed(self) -> BreedSpec:
		"""取得這隻貓對應的品種詳細資料；若找不到則預設回傳大橘貓。"""
		return BREED_CATALOG.get(self.breed_id, BREED_CATALOG["orange_tabby"])

	@property
	def voice(self) -> VoiceProfile:
		"""取得這隻貓對應的聲線資料；若找不到則預設回傳標準成貓聲。"""
		return VOICE_CATALOG.get(self.voice_id, VOICE_CATALOG["adult"])

	@property
	def habit_spec(self) -> HabitSpec:
		"""取得這隻貓的小習慣結構化設定，包含大腦意圖加權與偏好位置。"""
		return HABIT_CATALOG.get(self.habit_id, HABIT_CATALOG["typing_listener"])

	@property
	def effective_voice_pitch(self) -> float:
		"""回傳「聲線基準音高 + 個人微調音差」後的實際音調倍率，讓每隻貓叫聲略有不同。"""
		return round(max(0.68, min(1.38, self.voice.pitch_factor + self.voice_pitch_offset)), 3)

	def to_dict(self) -> Dict[str, object]:
		"""把貓咪資料轉成可以寫入 JSON 存檔的字典格式。"""
		return asdict(self)

	@classmethod
	def from_dict(cls, data: Dict[str, object]) -> "CatProfile":
		"""從 JSON 存檔還原貓咪資料，缺漏欄位會自動補上安全預設值。"""
		pref_raw = data.get("preferences")
		if isinstance(pref_raw, dict):
			raw_presence = str(pref_raw.get("presence_level", "normal"))
			raw_zone = str(pref_raw.get("selected_pet_zone", "head"))
			raw_weather = str(pref_raw.get("weather_mode", "auto_season"))
			raw_accessory = str(pref_raw.get("accessory", "none"))
			raw_amb_mode = str(pref_raw.get("ambient_narration_mode", "sound_first"))
			raw_door = str(pref_raw.get("door_mode", "ajar"))
			raw_preset = str(pref_raw.get("companion_preset", "daily_cozy"))
			raw_overlay_size = str(pref_raw.get("overlay_size", "off"))
			raw_overlay_theme = str(pref_raw.get("overlay_theme", "color"))
			valid_presets = COMPANION_PRESETS + ("custom",)
			valid_overlay_sizes = ("off", "small", "medium", "large")
			valid_overlay_themes = ("color", "high_contrast")
			try:
				raw_vocal_cd = float(pref_raw.get("passive_vocal_cooldown_sec", 30.0))
			except (TypeError, ValueError):
				raw_vocal_cd = 30.0
			preferences = UserPreferences(
				narration_enabled=bool(pref_raw.get("narration_enabled", True)),
				ambient_narration_mode=raw_amb_mode if raw_amb_mode in AMBIENT_NARRATION_MODES else "sound_first",
				master_volume=float(pref_raw.get("master_volume", 0.75)),
				ducking_ratio=float(pref_raw.get("ducking_ratio", 0.22)),
				keyboard_mischief_enabled=bool(pref_raw.get("keyboard_mischief_enabled", False)),
				presence_level=raw_presence if raw_presence in PRESENCE_LEVELS else "normal",
				selected_pet_zone=raw_zone if raw_zone in PET_ZONES else "head",
				midnight_zoomies_enabled=bool(pref_raw.get("midnight_zoomies_enabled", True)),
				weather_mode=raw_weather if raw_weather in WEATHER_MODES else "auto_season",
				owner_birthday=normalize_birthday_str(str(pref_raw.get("owner_birthday", ""))),
				custom_sounds_dir=str(pref_raw.get("custom_sounds_dir", "") or ""),
				accessory=raw_accessory if raw_accessory in ACCESSORY_IDS else "none",
				room_isolation_enabled=bool(pref_raw.get("room_isolation_enabled", True)),
				door_mode=raw_door if raw_door in DOOR_MODES else "ajar",
				companion_preset=raw_preset if raw_preset in valid_presets else "daily_cozy",
				meeting_auto_mute=bool(pref_raw.get("meeting_auto_mute", True)),
				output_device=str(pref_raw.get("output_device", "") or "").strip(),
				passive_vocal_cooldown_sec=max(0.0, min(300.0, raw_vocal_cd)),
				overlay_size=raw_overlay_size if raw_overlay_size in valid_overlay_sizes else "off",
				overlay_theme=raw_overlay_theme if raw_overlay_theme in valid_overlay_themes else "color",
				overlay_caption=bool(pref_raw.get("overlay_caption", True)),
			)
		else:
			preferences = UserPreferences()

		breed_id = str(data.get("breed_id", "orange_tabby"))
		if breed_id not in BREED_CATALOG:
			breed_id = "orange_tabby"
		voice_id = str(data.get("voice_id", "adult"))
		if voice_id not in VOICE_CATALOG:
			voice_id = "adult"

		breed = BREED_CATALOG[breed_id]
		raw_zones = data.get("zone_preferences")
		zone_prefs = dict(raw_zones) if isinstance(raw_zones, dict) else {}
		return cls(
			name=str(data.get("name") or _("小橘")),
			breed_id=breed_id,
			voice_id=voice_id,
			quirky_habit=str(data.get("quirky_habit") or ""),
			initial_playful=int(data.get("initial_playful", breed.playful_bias)),
			initial_clingy=int(data.get("initial_clingy", breed.clingy_bias)),
			initial_tsundere=int(data.get("initial_tsundere", breed.tsundere_bias)),
			adopted_timestamp=float(data.get("adopted_timestamp", 0.0)),
			loves_butt_pats=bool(data.get("loves_butt_pats", True)),
			preferences=preferences,
			habit_id=str(data.get("habit_id", "") or ""),
			talkative=int(data.get("talkative", 0) or 0),
			boldness=int(data.get("boldness", 0) or 0),
			gluttony=int(data.get("gluttony", 0) or 0),
			favorite_spot=str(data.get("favorite_spot", "") or ""),
			zone_preferences=zone_prefs,
			voice_pitch_offset=float(data.get("voice_pitch_offset", 0.0) or 0.0),
		)


def _clamp_trait(value: int) -> int:
	"""把性格數值限制在 10 到 95 之間，避免一開始就極端卡死。"""
	return max(10, min(95, value))


def _generate_zone_preferences(
	boldness: int,
	clingy: int,
	rng: random.Random,
) -> Dict[str, str]:
	"""為每隻貓生成四個部位的觸覺偏好：至少一個超喜歡，最多一個怕癢敏感。"""
	upper_zones = ["head", "chin", "back"]
	loved_zone = rng.choice(upper_zones)
	prefs: Dict[str, str] = {}
	ticklish_assigned = False

	for zone in upper_zones:
		if zone == loved_zone:
			prefs[zone] = "love"
		elif not ticklish_assigned and rng.random() < 0.55:
			prefs[zone] = "ticklish"
			ticklish_assigned = True
		else:
			prefs[zone] = "like"

	# 越膽大且黏人的貓，越有機會不排斥被摸肚子；內向或高戒心貓肚子多半怕癢
	belly_score = boldness + clingy
	roll = rng.random()
	if belly_score >= 135 and roll < 0.40:
		prefs["belly"] = "love"
	elif belly_score >= 105 and roll < 0.70:
		prefs["belly"] = "like"
	else:
		prefs["belly"] = "ticklish"
	return prefs


def _normalize_zone_preferences(
	raw: object,
	boldness: int,
	clingy: int,
	rng: random.Random,
) -> Dict[str, str]:
	"""檢查並補齊四部位喜好表，確保每個部位都有合法的偏好等級。"""
	if isinstance(raw, dict):
		cleaned: Dict[str, str] = {}
		all_valid = True
		for zone in PET_ZONES:
			val = raw.get(zone)
			if isinstance(val, str) and val in ZONE_PREFERENCE_LEVELS:
				cleaned[zone] = val
			else:
				all_valid = False
				break
		if all_valid:
			return cleaned
	return _generate_zone_preferences(boldness, clingy, rng)


def draw_random_cat(
	name: str,
	rng: Optional[random.Random] = None,
	adopted_timestamp: float = 0.0,
) -> CatProfile:
	"""為剛領養的貓咪進行抽卡，隨機抽出品種、聲線、多維個性、喜好部位與小習慣。"""
	generator = rng or random.Random()
	clean_name = name.strip() or _("小橘")
	breed_id = generator.choice(list(BREED_CATALOG.keys()))
	voice_id = generator.choice(list(VOICE_CATALOG.keys()))
	habit_id = generator.choice(list(HABIT_CATALOG.keys()))
	habit_spec = HABIT_CATALOG[habit_id]
	breed = BREED_CATALOG[breed_id]

	initial_playful = _clamp_trait(breed.playful_bias + generator.randint(-10, 10))
	initial_clingy = _clamp_trait(breed.clingy_bias + generator.randint(-10, 10))
	initial_tsundere = _clamp_trait(breed.tsundere_bias + generator.randint(-10, 10))
	talkative = _clamp_trait(breed.talkative_bias + generator.randint(-14, 14))
	boldness = _clamp_trait(breed.boldness_bias + generator.randint(-14, 14))
	gluttony = _clamp_trait(breed.gluttony_bias + generator.randint(-14, 14))

	# 依小習慣與品種偏好加權抽出這隻貓最常賴著的房間寶座
	spot_pool = list(FAVORITE_SPOT_POOL) + [sp for sp in habit_spec.preferred_spots if sp in ROOM_SPOTS] * 2
	if boldness <= 44 and "cardboard_box" in ROOM_SPOTS:
		spot_pool.extend(["cardboard_box", "cardboard_box"])
	if initial_clingy >= 65:
		spot_pool.extend(["lap", "desk_right"])
	favorite_spot = generator.choice(spot_pool)

	zone_preferences = _generate_zone_preferences(boldness, initial_clingy, generator)
	voice_pitch_offset = round(generator.uniform(-0.055, 0.055), 3)

	return CatProfile(
		name=clean_name,
		breed_id=breed_id,
		voice_id=voice_id,
		quirky_habit=habit_spec.display_text,
		initial_playful=initial_playful,
		initial_clingy=initial_clingy,
		initial_tsundere=initial_tsundere,
		adopted_timestamp=adopted_timestamp,
		loves_butt_pats=(generator.random() < 0.65),
		habit_id=habit_id,
		talkative=talkative,
		boldness=boldness,
		gluttony=gluttony,
		favorite_spot=favorite_spot,
		zone_preferences=zone_preferences,
		voice_pitch_offset=voice_pitch_offset,
	)
