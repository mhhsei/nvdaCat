"""弱視友善高對比視覺插畫對照表：確保每一個音效與生活事件都有專屬圖片與短標籤。

設計原則：
1. 100% 覆蓋守門：``audio_engine.py`` 的 54 個基礎音效與 19 個生活音效（共 73 個）
   全數註冊在 ``CUE_VISUAL_MAP``，並由單元測試強制檢查，未來新增功能若漏圖會直接失敗。
2. 弱視友善：16 張統一風格高對比透明 PNG（粗黑外框＋純白貼紙邊），在深淺桌布上都清楚。
3. 預設關閉：浮動視窗大小預設為 ``off``，使用者可從 NVDA 設定頁自由開啟與調整大小配色。
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Dict, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 16 張高對比透明插畫 ID 清單
SPRITE_IDS: Tuple[str, ...] = (
	"idle_sit",
	"sleep_curl",
	"happy_purr",
	"slow_blink",
	"angry_hiss",
	"eat_drink",
	"run_play",
	"box_hide",
	"groom_clean",
	"litter_box",
	"window_watch",
	"mischief_paw",
	"gift_loot",
	"duo_cats",
	"festival_fun",
	"away_mat",
)

OVERLAY_SIZES: Tuple[str, ...] = ("off", "small", "medium", "large")
OVERLAY_SIZE_LABELS: Dict[str, str] = {
	"off": _("關閉"),
	"small": _("小 (160)"),
	"medium": _("中 (240)"),
	"large": _("大 (340)"),
}
OVERLAY_SIZE_PX: Dict[str, int] = {
	"off": 0,
	"small": 160,
	"medium": 240,
	"large": 340,
}

OVERLAY_THEMES: Tuple[str, ...] = ("color", "high_contrast")
OVERLAY_THEME_LABELS: Dict[str, str] = {
	"color": _("高對比彩圖"),
	"high_contrast": _("黑底黃框"),
}


@dataclass(frozen=True)
class VisualSpec:
	"""單一音效或事件對應的高對比插畫與大字短標籤。"""

	sprite_id: str
	label: str
	hold_sec: float = 4.5


# 全部 73 個音效代號（54 基礎 + 19 生活）的完整視覺對照表
CUE_VISUAL_MAP: Dict[str, VisualSpec] = {
	# --- 54 個基礎音效 ---
	"ambient_groom": VisualSpec("groom_clean", _("安靜理毛")),
	"bag_roll": VisualSpec("box_hide", _("鑽袋翻滾")),
	"ball_roll": VisualSpec("run_play", _("玩鈴鐺球")),
	"belly_flop": VisualSpec("sleep_curl", _("攤肚躺平")),
	"bowl_clink": VisualSpec("eat_drink", _("碰碗吃飯")),
	"brush_fur": VisualSpec("groom_clean", _("舒服梳毛")),
	"cardboard_rustle": VisualSpec("box_hide", _("窩紙箱")),
	"cat_hiccup": VisualSpec("idle_sit", _("打小嗝")),
	"cat_sneeze": VisualSpec("idle_sit", _("哈啾！")),
	"chirp_ekekek": VisualSpec("window_watch", _("盯鳥咔咔叫")),
	"clumsy_slip": VisualSpec("run_play", _("腳滑啦！")),
	"collar_bell": VisualSpec("idle_sit", _("叮鈴鈴")),
	"cup_crash": VisualSpec("mischief_paw", _("推倒杯子！"), 5.5),
	"cup_telegraph": VisualSpec("mischief_paw", _("偷推杯子"), 5.0),
	"door_scratch": VisualSpec("run_play", _("抓門進來")),
	"drink_lap": VisualSpec("eat_drink", _("喝水水")),
	"eat_crunch": VisualSpec("eat_drink", _("咔滋吃飯")),
	"fountain_water": VisualSpec("eat_drink", _("飲水機流水")),
	"gift_drop": VisualSpec("gift_loot", _("送你禮物！"), 6.0),
	"head_shake": VisualSpec("groom_clean", _("甩甩頭")),
	"high_jump_down": VisualSpec("run_play", _("跳下書桌")),
	"hiss_nip": VisualSpec("angry_hiss", _("哈氣警告！"), 5.0),
	"jump_desk": VisualSpec("run_play", _("跳上書桌")),
	"keyboard_patter": VisualSpec("mischief_paw", _("踩鍵盤搗蛋"), 5.0),
	"knead_blanket": VisualSpec("happy_purr", _("踩奶呼嚕")),
	"litter_dig": VisualSpec("litter_box", _("扒貓砂")),
	"litter_scoop": VisualSpec("litter_box", _("清貓砂")),
	"meow_complain": VisualSpec("angry_hiss", _("抱怨唔喵")),
	"meow_curious": VisualSpec("idle_sit", _("好奇嗯？")),
	"meow_happy": VisualSpec("happy_purr", _("開心喵喵")),
	"meow_lazy": VisualSpec("sleep_curl", _("懶洋洋喵")),
	"nose_boop": VisualSpec("slow_blink", _("碰碰鼻子")),
	"nuzzle_purr": VisualSpec("happy_purr", _("蹭蹭呼嚕")),
	"paw_dash": VisualSpec("run_play", _("飛奔衝刺")),
	"paw_lick": VisualSpec("groom_clean", _("舔爪爪")),
	"paw_steps": VisualSpec("run_play", _("哒哒腳步")),
	"pomodoro_chime": VisualSpec("happy_purr", _("專注完成！"), 6.0),
	"purr_loud": VisualSpec("happy_purr", _("大聲呼嚕")),
	"purr_soft": VisualSpec("happy_purr", _("輕輕呼嚕")),
	"scratch_post": VisualSpec("mischief_paw", _("抓貓抓板")),
	"sleepy_sigh": VisualSpec("sleep_curl", _("打盹嘆氣"), 6.0),
	"soft_rain": VisualSpec("window_watch", _("窗外下雨")),
	"startled_run": VisualSpec("angry_hiss", _("嚇一跳！"), 5.0),
	"stretch_yawn": VisualSpec("sleep_curl", _("伸懶腰哈欠")),
	"tail_thump": VisualSpec("angry_hiss", _("甩尾巴警戒")),
	"trash_rustle": VisualSpec("box_hide", _("翻垃圾桶")),
	"treat_bag": VisualSpec("eat_drink", _("零食袋響了")),
	"trill_greet": VisualSpec("happy_purr", _("布嚕打招呼")),
	"tuck_blanket": VisualSpec("sleep_curl", _("鑽被窩睡覺")),
	"tug_growl": VisualSpec("angry_hiss", _("拔河低吼")),
	"wand_swish": VisualSpec("run_play", _("追逗貓棒")),
	"welcome_home": VisualSpec("happy_purr", _("歡迎回家！"), 6.0),
	"wood_charm": VisualSpec("gift_loot", _("木頭吊飾")),
	"zoomies_run": VisualSpec("run_play", _("暴衝跑酷！"), 6.0),
	# --- 19 個進階生活音效 ---
	"alarm_face_step": VisualSpec("mischief_paw", _("肉球踩臉！"), 6.0),
	"alarm_meow_soft": VisualSpec("idle_sit", _("早安叫你"), 6.0),
	"alarm_pat_head": VisualSpec("mischief_paw", _("拍拍你頭！"), 6.0),
	"alarm_urgent_meow": VisualSpec("angry_hiss", _("快起床啊！"), 6.0),
	"box_rustle": VisualSpec("box_hide", _("玩新紙箱")),
	"christmas_bell_roll": VisualSpec("festival_fun", _("聖誕掉鈴鐺"), 6.0),
	"dream_mumble": VisualSpec("sleep_curl", _("說夢話中")),
	"duo_meow_duet": VisualSpec("duo_cats", _("雙貓合唱"), 5.5),
	"ear_twitch": VisualSpec("window_watch", _("轉動耳朵")),
	"firecracker_pop": VisualSpec("festival_fun", _("鞭炮嚇躲"), 6.0),
	"ghost_growl": VisualSpec("angry_hiss", _("盯牆角炸毛"), 5.5),
	"hairball_cough": VisualSpec("angry_hiss", _("吐毛球了"), 6.0),
	"litter_accident": VisualSpec("litter_box", _("尿腳踏墊！"), 6.0),
	"neighbor_standoff": VisualSpec("duo_cats", _("窗外鄰居貓"), 5.5),
	"shutdown_sit_bye": VisualSpec("idle_sit", _("門口道別")),
	"squish_step": VisualSpec("litter_box", _("踩到東西！")),
	"startup_run_greet": VisualSpec("happy_purr", _("衝來迎接！"), 6.0),
	"step_soft": VisualSpec("box_hide", _("小心探頭")),
	"water_lap_cup": VisualSpec("eat_drink", _("偷喝你水！")),
}

# 核心事件代號對應表（沒有直接音效名稱或需要覆蓋字幕時使用）
EVENT_VISUAL_MAP: Dict[str, VisualSpec] = {
	"entered_sleep": VisualSpec("sleep_curl", _("熟睡打盹中"), 8.0),
	"entered_lounge": VisualSpec("idle_sit", _("安靜放空中"), 6.0),
	"woke_up": VisualSpec("idle_sit", _("睡飽伸懶腰"), 4.5),
	"away_wandering": VisualSpec("away_mat", _("外出遊蕩中"), 8.0),
	"wander_returned": VisualSpec("gift_loot", _("遊蕩回來了"), 6.0),
	"alarm_ring": VisualSpec("idle_sit", _("起床鬧鐘響"), 6.0),
	"alarm_face_step": VisualSpec("mischief_paw", _("肉球踩臉！"), 6.0),
	"alarm_urgent_meow": VisualSpec("angry_hiss", _("緊急叫起床"), 6.0),
	"hairball_cough": VisualSpec("angry_hiss", _("吐毛球了！"), 6.0),
	"litter_mat_accident": VisualSpec("litter_box", _("尿腳踏墊！"), 6.0),
	"seat_stolen": VisualSpec("mischief_paw", _("椅子被佔走"), 6.0),
	"stolen_user_water": VisualSpec("eat_drink", _("偷喝你水！"), 5.0),
	"christmas_tree_bell": VisualSpec("festival_fun", _("聖誕掉鈴鐺"), 6.0),
	"firecracker_hide": VisualSpec("festival_fun", _("過年躲鞭炮"), 6.0),
	"winter_pc_vent_warm": VisualSpec("sleep_curl", _("散熱口取暖"), 6.0),
	"adult_jump_milestone": VisualSpec("run_play", _("跳上高書架"), 6.5),
	"kitten_jump_slip": VisualSpec("run_play", _("幼貓跳滑倒"), 5.0),
	"duo_observe": VisualSpec("duo_cats", _("雙貓互看"), 5.5),
	"duo_jealous": VisualSpec("duo_cats", _("雙貓爭寵"), 5.5),
	"duo_chase": VisualSpec("duo_cats", _("雙貓追打"), 5.5),
	"duo_groom": VisualSpec("duo_cats", _("雙貓互舔"), 5.5),
	"vet_carrier": VisualSpec("box_hide", _("躲外出籠！"), 6.0),
	"slow_blink": VisualSpec("slow_blink", _("慢眨眼信任"), 5.0),
	"delivery_box_arrived": VisualSpec("box_hide", _("網購新紙箱"), 6.0),
	"neighbor_standoff": VisualSpec("duo_cats", _("窗外鄰居貓"), 5.5),
	"ghost_corner": VisualSpec("angry_hiss", _("盯牆角炸毛"), 5.5),
	"dream_talk": VisualSpec("sleep_curl", _("熟睡說夢話"), 5.5),
	"focus_on": VisualSpec("sleep_curl", _("專注休息中"), 6.0),
	"focus_off": VisualSpec("happy_purr", _("專注結束！"), 4.5),
	"gift_drop": VisualSpec("gift_loot", _("送你禮物！"), 6.0),
	"cup_push": VisualSpec("mischief_paw", _("推倒杯子！"), 5.5),
	"keyboard_walk": VisualSpec("mischief_paw", _("踩鍵盤搗蛋"), 5.0),
}


def get_images_dir() -> str:
	"""回傳高對比插畫 PNG 的資料夾路徑。"""
	return os.path.join(os.path.dirname(__file__), "images")


def get_sprite_path(sprite_id: str) -> str:
	"""回傳指定插畫 ID 對應的透明 PNG 完整路徑。"""
	safe_id = sprite_id if sprite_id in SPRITE_IDS else "idle_sit"
	return os.path.join(get_images_dir(), f"{safe_id}.png")


def resolve_visual_for_cue(cue: str, is_away: bool = False) -> VisualSpec:
	"""依音效代號找出對應高對比插畫；貓外出遊蕩時一律顯示空門墊。"""
	if is_away:
		return VisualSpec("away_mat", _("外出遊蕩中"), 6.0)
	return CUE_VISUAL_MAP.get(cue, VisualSpec("idle_sit", _("陪你發呆中"), 4.0))


def resolve_visual_for_event(event_name: str, is_away: bool = False) -> VisualSpec:
	"""依事件代號找出對應高對比插畫；貓外出遊蕩時一律顯示空門墊。"""
	if is_away:
		return VisualSpec("away_mat", _("外出遊蕩中"), 6.0)
	return EVENT_VISUAL_MAP.get(event_name, VisualSpec("idle_sit", _("陪你發呆中"), 4.0))
