"""純 Python 超小神經貓腦模組：讓電子貓具備本能推論、行為連續弧、情緒餘韻與線上習慣學習。

這個模組完全不需要任何外部 AI 軟體（例如 Ollama）或第三方數值套件，只用 Python 內建的數學函式，
就能在背景毫秒級運轉一隻「活生生的貓腦」，包含四大核心機制：
1. TinyFelinePolicyNet（16 -> 12 -> 10 微型神經網路）：
   讀入飢餓、疲勞、精力、孤單、好奇、戒心、黏人餘溫、性格、環境溫暖度與主人忙碌度等 16 個感官特徵，
   結合「半馬可夫狀態慣性矩陣」（剛睡醒不會瞬間暴衝）與安全遮罩，算出 10 種貓咪當下最想做的行為意圖機率。
2. 連續可打斷微行為弧（ActiveBehaviorArc）：
   把每個行為拆成 3 到 4 個小階段（例如：發現目標 -> 潛行靠近 -> 輕聲試探 -> 善後），
   每一步隔幾秒推進，途中若你叫牠、摸牠或喊停，牠會帶著當下情境被打斷（例如從打盹迷糊醒來）。
3. 短期情緒餘韻（wariness / curiosity / attachment_glow）：
   被嚇到或摸肚被踢後會留下一段指數量化的「戒心」，不會下一秒馬上失憶；被輕搔下巴或吃零食則會緩慢累積安心黏人感。
4. 線上制約學習（Online Reinforcement Learning）：
   記住牠主動做某件事後 45 秒內你有沒有理牠、摸牠還是大喊不行，動態微調神經網路的殘差權重，
   同時用 24 小時滑動平均記住你最常陪牠與放飯的時段，越養越像專屬於你的真實貓咪。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Dict, List, Optional, Sequence, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


def _clamp_float(value: float, low: float = 0.0, high: float = 1.0) -> float:
	"""把浮點數安全夾在指定範圍內，避免極端數值造成計算溢位。"""
	return max(low, min(high, float(value)))


# 16 維貓咪感官與環境特徵名稱（全部歸一化到 0.0 ~ 1.0）
FEATURE_NAMES: Tuple[str, ...] = (
	"hunger",           # 0: 飢餓程度（越餓越接近 1）
	"fatigue",          # 1: 疲勞睏意（精力越低越接近 1）
	"arousal",          # 2: 清醒精力（精力越高越接近 1）
	"loneliness",       # 3: 孤單度（距離上次互動越久越接近 1）
	"curiosity",        # 4: 好奇餘韻（視窗切換、通知、新裝置會推高）
	"wariness",         # 5: 戒心餘韻（剛被踢、嚇到、喊停會留下戒備）
	"attachment_glow",  # 6: 黏人餘溫（剛被摸下巴、吃零食、聽悄悄話會升高）
	"mood_norm",        # 7: 當下心情（0 ~ 1）
	"playful_norm",     # 8: 愛玩性格傾向（0 ~ 1）
	"clingy_norm",      # 9: 黏人性格傾向（0 ~ 1）
	"tsundere_norm",    # 10: 傲嬌性格傾向（0 ~ 1）
	"warmth_pull",      # 11: 屋內熱源與陽光吸引力（散熱口發熱或有陽光斑）
	"rain_or_night",    # 12: 下雨、冬天或深夜氛圍
	"owner_busy",       # 13: 主人正在快速打字或專心閱讀
	"bowl_or_cup_cue",  # 14: 飯碗水碗快空或桌上有杯子／玩具球吸引注意
	"habit_hour_bias",  # 15: 這個小時主人平常有多常跟牠互動（24 小時習慣記憶）
)

# 13 種貓咪行為意圖（前 10 個順序維持不變以相容舊存檔，尾端新增自由靜態與邀玩意圖）
INTENT_IDS: Tuple[str, ...] = (
	"deep_nap",           # 0: 窩著沉睡打盹
	"groom_relax",        # 1: 坐著理毛舔腳放空
	"warm_spot",          # 2: 跑去散熱口或陽光斑取暖
	"patrol_room",        # 3: 巡視房間角落與紙箱回收筒
	"window_stalk",       # 4: 在窗台盯著外面小鳥或雨滴
	"solo_play",          # 5: 自己追鈴鐺球、抓板或鑽紙箱玩
	"seek_food_water",    # 6: 去飯碗水碗吃幾口或提醒補飯
	"cling_quiet",        # 7: 安靜靠在主人腿邊或手腕旁呼嚕陪伴
	"solicit_attention",  # 8: 湊過來刷存在感、輕叫討摸
	"mischief_test",      # 9: 試探性靠近桌邊杯子或鍵盤想搞怪
	"loaf_watch",         # 10: 縮成小麵包在桌邊或腿旁安靜發呆偷看你
	"stretch_shift",      # 11: 大伸懶腰或換個舒服角落趴好
	"invite_play",        # 12: 把玩具頂到你手邊主動邀玩
)

INTENT_TO_INDEX: Dict[str, int] = {intent: idx for idx, intent in enumerate(INTENT_IDS)}

INTENT_LABELS: Dict[str, str] = {
	"deep_nap": _("窩在舒適角落沉睡打盹"),
	"groom_relax": _("安靜舔毛整理儀容放空"),
	"warm_spot": _("窩在陽光斑或電腦暖風旁取暖"),
	"patrol_room": _("在房間巡邏嗅聞各個角落"),
	"window_stalk": _("趴在窗台邊盯著外面動靜"),
	"solo_play": _("自己追球或去貓抓板玩耍"),
	"seek_food_water": _("去飯碗與水碗旁邊覓食喝水"),
	"cling_quiet": _("安靜靠在你身旁陪你工作"),
	"solicit_attention": _("湊過來想刷存在感討你理牠"),
	"mischief_test": _("鬼鬼祟祟試探桌邊東西想搗蛋"),
	"loaf_watch": _("縮成小麵包安靜發呆偷看你"),
	"stretch_shift": _("大伸懶腰翻身換個舒服姿勢"),
	"invite_play": _("把玩具頂到你手邊主動邀你玩"),
}


@dataclass(frozen=True)
class ArcStep:
	"""定義連續行為弧中的單一微動作階段，用小聲音與停頓演出真貓節奏。"""

	stage_name: str
	delay_sec: float
	target_spot: str
	cue: str
	move_cue: Optional[str] = None
	gain_scale: float = 0.72
	use_ambient_track: bool = False
	story_line: str = ""
	mood_delta: int = 0
	energy_delta: int = 0
	triggers_cup_mischief: bool = False
	triggers_play_invite: bool = False
	enters_rest_mode: Optional[str] = None


@dataclass
class ActiveBehaviorArc:
	"""紀錄目前正在房間裡連續演出中的貓咪行為弧與剩餘微步驟。"""

	intent: str
	steps: List[ArcStep]
	step_index: int = 0
	next_step_ts: float = 0.0
	started_ts: float = 0.0
	context_features: List[float] = field(default_factory=list)


@dataclass
class PendingReinforcement:
	"""紀錄剛發起的行為意圖，用來觀察接下來 45 秒內主人有沒有理牠以進行學習。"""

	intent: str
	features: List[float]
	started_ts: float
	reinforced: bool = False


# ==================== 超小神經網路權重（16 -> 12 -> 10，僅 334 個參數） ====================
# 隱藏層 12 顆神經元各代表一個貓咪內在驅力組合（順序對應）：
# H0: 睡意睏倦  H1: 飢渴覓食  H2: 窗台獵奇  H3: 巡房好奇  H4: 精力玩耍  H5: 趨暖窩著
# H6: 陪工黏人  H7: 主動討拍  H8: 放鬆理毛  H9: 調皮試探  H10: 戒心退縮 H11: 傲嬌保距
_BASE_W1: Tuple[Tuple[float, ...], ...] = (
	# h  fat  aro  lon  cur  war  att  moo  pla  cli  tsu  wrm  rng  bsy  cue  hab
	(-0.4, 2.2, -1.6, -0.3, -0.4, 0.2, 0.1, 0.2, -0.3, 0.0, 0.1, 0.4, 0.8, 0.3, -0.3, -0.2),  # H0 睡意
	(2.6, -0.5, 0.3, 0.1, 0.0, -0.2, 0.0, -0.2, 0.0, 0.0, 0.0, -0.1, 0.0, 0.0, 1.4, 0.1),     # H1 飢渴
	(-0.2, -0.6, 1.0, -0.2, 1.8, -0.5, 0.0, 0.2, 0.5, -0.2, 0.2, 0.2, 0.4, -0.2, 0.1, 0.0),   # H2 窗台獵奇
	(-0.1, -0.6, 1.1, 0.0, 1.6, -0.3, 0.1, 0.3, 0.6, 0.0, 0.1, 0.0, 0.0, 0.2, 0.4, 0.0),      # H3 巡房好奇
	(-0.3, -1.2, 1.8, 0.2, 0.6, -0.6, 0.2, 0.6, 1.5, -0.2, -0.1, -0.1, -0.2, 0.4, 0.7, 0.0),  # H4 自己玩耍
	(-0.2, 0.8, -0.5, 0.0, -0.2, -0.2, 0.4, 0.3, -0.2, 0.3, 0.0, 2.2, 0.7, 0.2, -0.1, 0.0),   # H5 趨暖依偎
	(-0.2, 0.3, -0.3, 0.2, -0.2, -0.8, 1.3, 0.4, -0.2, 1.5, -0.8, 0.4, 0.3, 1.3, -0.2, 0.2),  # H6 安靜陪工
	(0.2, -0.5, 0.5, 1.7, 0.2, -0.9, 1.0, 0.3, 0.2, 1.3, -0.7, -0.1, 0.0, -1.0, 0.2, 1.0),    # H7 刷存在感
	(-0.3, -0.1, 0.1, -0.2, -0.1, -0.5, 0.3, 1.0, -0.2, 0.0, 0.2, 0.1, 0.1, 0.3, -0.2, -0.1), # H8 放鬆理毛
	(-0.2, -1.0, 1.5, 0.9, 0.6, -0.7, -0.1, 0.2, 1.4, -0.2, 0.5, -0.1, 0.2, -0.8, 0.9, 0.3),  # H9 調皮試探
	(0.0, 0.0, 0.0, -0.2, -0.2, 2.4, -1.0, -0.5, -0.2, -0.5, 1.0, 0.0, 0.1, 0.2, -0.2, -0.2), # H10 戒心退縮
	(0.0, 0.1, 0.0, -0.3, 0.1, 0.8, -0.8, 0.0, 0.0, -1.0, 1.6, 0.2, 0.0, 0.4, 0.0, -0.2),     # H11 傲嬌距離
)

_BASE_B1: Tuple[float, ...] = (
	-0.45, -1.10, -0.35, -0.30, -0.55, -0.55, -0.45, -0.45, 0.05, -0.85, -0.45, -0.25,
)

# 輸出層 13 個意圖對應 12 顆隱藏驅力的連接權重
_BASE_W2: Tuple[Tuple[float, ...], ...] = (
	# H0睡  H1餓  H2窗  H3巡  H4玩  H5暖  H6陪  H7討  H8毛  H9皮  H10戒 H11傲
	(2.3, -0.9, -0.8, -0.7, -1.2, 0.7, 0.2, -0.8, 0.3, -1.1, 0.3, 0.2),    # 0 deep_nap
	(0.4, -0.4, -0.2, 0.1, -0.4, 0.2, 0.2, -0.2, 1.9, -0.5, 0.5, 0.5),     # 1 groom_relax
	(0.4, -0.4, -0.2, -0.2, -0.5, 2.3, 0.3, -0.3, 0.3, -0.5, 0.2, 0.2),    # 2 warm_spot
	(-0.6, -0.2, 0.5, 2.0, 0.4, -0.2, -0.3, -0.1, 0.1, 0.2, 0.4, 0.5),     # 3 patrol_room
	(-0.6, -0.3, 2.1, 0.5, 0.3, 0.0, -0.3, -0.2, 0.1, 0.1, 0.3, 0.5),      # 4 window_stalk
	(-1.0, -0.4, 0.3, 0.6, 2.2, -0.3, -0.4, 0.0, -0.2, 0.5, -0.4, -0.1),   # 5 solo_play
	(-0.6, 2.8, -0.3, 0.1, -0.3, -0.2, -0.3, 0.2, -0.2, -0.2, -0.2, 0.0),  # 6 seek_food_water
	(0.2, -0.3, -0.4, -0.4, -0.6, 0.4, 2.1, 0.3, 0.2, -0.6, -0.8, -0.8),   # 7 cling_quiet
	(-0.8, 0.3, -0.2, -0.1, 0.1, -0.3, 0.5, 2.2, -0.2, 0.2, -1.0, -0.7),   # 8 solicit_attention
	(-1.1, -0.2, 0.1, 0.3, 0.6, -0.4, -0.6, 0.2, -0.4, 2.2, -0.7, 0.1),    # 9 mischief_test
	(0.6, -0.4, 0.2, -0.2, -0.8, 0.4, 1.4, -0.2, 1.0, -0.7, 0.2, 0.3),     # 10 loaf_watch
	(0.3, -0.2, 0.1, 0.2, -0.2, 0.5, 0.3, -0.2, 1.1, -0.4, 0.1, 0.1),      # 11 stretch_shift
	(-0.9, -0.3, 0.1, 0.3, 1.5, -0.3, 0.4, 1.4, -0.2, 0.4, -0.9, -0.5),    # 12 invite_play
)

_BASE_B2: Tuple[float, ...] = (
	-0.15, 0.15, -0.25, 0.00, 0.05, -0.15, -0.35, -0.05, -0.20, -0.65, -0.10, -0.15, -0.45,
)

# 半馬可夫狀態慣性：決定從「剛做完的意圖」平滑轉移到「下一個意圖」的logit加成與抑制
# 避免貓咪剛睡到一半突然暴衝搞破壞，讓一天的生活節奏有真實的因果過渡。
TRANSITION_LOGIT_BIAS: Dict[str, Dict[str, float]] = {
	"deep_nap": {
		"deep_nap": 0.70,
		"groom_relax": 0.95,
		"stretch_shift": 0.65,
		"warm_spot": 0.45,
		"cling_quiet": 0.35,
		"seek_food_water": 0.25,
		"solo_play": -1.80,
		"invite_play": -2.20,
		"mischief_test": -2.60,
	},
	"groom_relax": {
		"deep_nap": 0.45,
		"warm_spot": 0.35,
		"patrol_room": 0.30,
		"window_stalk": 0.30,
		"cling_quiet": 0.35,
		"mischief_test": -0.50,
	},
	"warm_spot": {
		"deep_nap": 0.80,
		"groom_relax": 0.60,
		"warm_spot": 0.35,
		"solo_play": -1.10,
		"mischief_test": -1.50,
	},
	"patrol_room": {
		"window_stalk": 0.65,
		"solo_play": 0.45,
		"seek_food_water": 0.35,
		"mischief_test": 0.25,
		"deep_nap": -0.50,
	},
	"window_stalk": {
		"patrol_room": 0.55,
		"groom_relax": 0.45,
		"solo_play": 0.40,
		"cling_quiet": 0.20,
		"deep_nap": -0.45,
	},
	"solo_play": {
		"solo_play": 0.25,
		"patrol_room": 0.45,
		"seek_food_water": 0.55,
		"groom_relax": 0.55,
		"mischief_test": 0.20,
		"deep_nap": -0.30,
	},
	"seek_food_water": {
		"groom_relax": 0.95,
		"deep_nap": 0.55,
		"cling_quiet": 0.35,
		"patrol_room": 0.20,
		"seek_food_water": -1.20,
		"mischief_test": -1.00,
	},
	"cling_quiet": {
		"deep_nap": 0.60,
		"groom_relax": 0.55,
		"cling_quiet": 0.40,
		"solicit_attention": 0.35,
		"mischief_test": -1.30,
	},
	"solicit_attention": {
		"cling_quiet": 0.55,
		"groom_relax": 0.40,
		"patrol_room": 0.35,
		"mischief_test": 0.30,
		"solicit_attention": -0.60,
	},
	"mischief_test": {
		"patrol_room": 0.65,
		"groom_relax": 0.55,
		"solo_play": 0.35,
		"mischief_test": -1.80,
	},
	"loaf_watch": {
		"deep_nap": 0.55,
		"cling_quiet": 0.45,
		"stretch_shift": 0.45,
		"groom_relax": 0.40,
		"mischief_test": -1.40,
	},
	"stretch_shift": {
		"loaf_watch": 0.45,
		"seek_food_water": 0.35,
		"patrol_room": 0.35,
		"cling_quiet": 0.30,
	},
	"invite_play": {
		"solo_play": 0.60,
		"solicit_attention": 0.35,
		"groom_relax": 0.35,
		"invite_play": -1.50,
	},
}


class TinyFelinePolicyNet:
	"""超小前饋神經行為決策模型（16 -> 12 -> 10），毫秒級算出當下貓咪意圖機率。"""

	def forward_logits(
		self,
		features: Sequence[float],
		prev_intent: str = "groom_relax",
		online_weights: Optional[Sequence[Sequence[float]]] = None,
		recent_intents: Sequence[str] = (),
		allow_mischief: bool = True,
		has_warm_spot: bool = True,
		personality_bias: Optional[Dict[str, float]] = None,
		allowed_intents: Optional[Sequence[str]] = None,
	) -> Dict[str, float]:
		"""執行兩層神經網路前向傳播，加上狀態慣性、先天個性先驗、線上殘差權重與物理安全遮罩。"""
		# 確保輸入特徵長度固定為 16 維並安全落在 [0, 1]
		x = [_clamp_float(features[i] if i < len(features) else 0.0, 0.0, 1.0) for i in range(16)]

		# 第一層：16 -> 12（雙曲正切 tanh 啟用函數，把線性組合壓在平滑的 -1 ~ +1）
		hidden: List[float] = []
		for h_idx in range(12):
			row = _BASE_W1[h_idx]
			acc = _BASE_B1[h_idx]
			for f_idx in range(16):
				acc += row[f_idx] * x[f_idx]
			hidden.append(math.tanh(acc))

		# 第二層：12 -> 10，同時疊加「線上制約學習殘差權重」與「半馬可夫狀態慣性」
		trans_bias = TRANSITION_LOGIT_BIAS.get(prev_intent, {})
		logits: Dict[str, float] = {}
		for o_idx, intent in enumerate(INTENT_IDS):
			w_row = _BASE_W2[o_idx]
			score = _BASE_B2[o_idx]
			for h_idx in range(12):
				score += w_row[h_idx] * hidden[h_idx]

			# 加上這隻貓針對特定情境學出來的個人習慣殘差權重
			if online_weights is not None and o_idx < len(online_weights):
				ow_row = online_weights[o_idx]
				for f_idx in range(min(16, len(ow_row))):
					score += ow_row[f_idx] * x[f_idx]

			# 加上前一狀態過渡慣性，避免上一秒睡死下一秒突兀暴衝
			score += trans_bias.get(intent, 0.0)

			# 輕微抑制最近剛連演過太多次的同一個意圖，保留多樣新鮮感
			if recent_intents:
				repeat_cnt = sum(1 for past in recent_intents[-4:] if past == intent)
				if repeat_cnt > 0:
					score -= 0.45 * repeat_cnt

			# 加上這隻貓與生俱來的性格／小習慣／寶座先驗偏置（不寫入線上學習矩陣）
			if personality_bias:
				score += float(personality_bias.get(intent, 0.0))

			# 物理與安全遮罩（及休眠／放空狀態下的意圖限制遮罩）
			if allowed_intents is not None and intent not in allowed_intents:
				score = -9.0
			if intent == "mischief_test" and not allow_mischief:
				score = -9.0
			if intent == "warm_spot" and not has_warm_spot:
				score -= 1.8

			logits[intent] = score

		return logits

	def forward(
		self,
		features: Sequence[float],
		prev_intent: str = "groom_relax",
		online_weights: Optional[Sequence[Sequence[float]]] = None,
		recent_intents: Sequence[str] = (),
		allow_mischief: bool = True,
		has_warm_spot: bool = True,
		personality_bias: Optional[Dict[str, float]] = None,
		allowed_intents: Optional[Sequence[str]] = None,
	) -> Dict[str, float]:
		"""把神經網路輸出的 logits 依當下好奇與疲勞調節溫度，轉為總和為 1 的機率分佈。"""
		logits = self.forward_logits(
			features=features,
			prev_intent=prev_intent,
			online_weights=online_weights,
			recent_intents=recent_intents,
			allow_mischief=allow_mischief,
			has_warm_spot=has_warm_spot,
			personality_bias=personality_bias,
			allowed_intents=allowed_intents,
		)
		fatigue = _clamp_float(features[1] if len(features) > 1 else 0.0)
		curiosity = _clamp_float(features[4] if len(features) > 4 else 0.2)
		playful = _clamp_float(features[8] if len(features) > 8 else 0.5)

		# 越愛玩、越好奇時思考比較跳躍；越疲倦時注意力集中、溫度較低
		temperature = _clamp_float(0.55 + 0.28 * playful + 0.14 * curiosity - 0.22 * fatigue, 0.35, 1.05)

		scaled = {k: v / temperature for k, v in logits.items()}
		max_val = max(scaled.values())
		exps = {k: math.exp(max(-30.0, v - max_val)) for k, v in scaled.items()}
		total = sum(exps.values()) or 1.0
		return {k: v / total for k, v in exps.items()}

	def sample_intent(
		self,
		features: Sequence[float],
		prev_intent: str = "groom_relax",
		online_weights: Optional[Sequence[Sequence[float]]] = None,
		recent_intents: Sequence[str] = (),
		allow_mischief: bool = True,
		has_warm_spot: bool = True,
		rng: Optional[random.Random] = None,
		personality_bias: Optional[Dict[str, float]] = None,
		allowed_intents: Optional[Sequence[str]] = None,
	) -> Tuple[str, Dict[str, float]]:
		"""依計算出的機率分佈抽樣決定這次貓咪最想做的行為意圖。"""
		probs = self.forward(
			features=features,
			prev_intent=prev_intent,
			online_weights=online_weights,
			recent_intents=recent_intents,
			allow_mischief=allow_mischief,
			has_warm_spot=has_warm_spot,
			personality_bias=personality_bias,
			allowed_intents=allowed_intents,
		)
		generator = rng or random.Random()
		roll = generator.random()
		cumulative = 0.0
		chosen = INTENT_IDS[0]
		for intent in INTENT_IDS:
			cumulative += probs[intent]
			if roll <= cumulative:
				chosen = intent
				break
		return chosen, probs


def _default_online_weights() -> List[List[float]]:
	"""建立全為 0 的 10x16 線上制約學習殘差矩陣。"""
	return [[0.0 for _ in range(16)] for _ in range(len(INTENT_IDS))]


class CatBrain:
	"""統籌貓咪感官特徵提取、神經網路決策、連續微行為弧、情緒餘韻與線上學習的大腦。"""

	WARINESS_HALF_LIFE = 420.0
	CURIOSITY_HALF_LIFE = 240.0
	ATTACHMENT_HALF_LIFE = 480.0
	REINFORCE_WINDOW_SEC = 45.0
	LEARNING_RATE = 0.14

	def __init__(
		self,
		state_dict: Optional[Dict[str, object]] = None,
		rng: Optional[random.Random] = None,
		clock=None,
		profile=None,
	):
		self.rng = rng or random.Random()
		self.clock = clock
		self.policy = TinyFelinePolicyNet()

		now = self._now()
		self.wariness: float = 0.0
		self.curiosity: float = 0.25
		self.attachment_glow: float = 0.20
		self.last_drive_ts: float = now
		self.last_intent: str = "groom_relax"
		self.online_weights: List[List[float]] = _default_online_weights()
		self.hourly_interaction_ema: List[float] = [0.15 for _ in range(24)]
		self.hourly_feed_ema: List[float] = [0.05 for _ in range(24)]
		self.recent_intents: List[str] = []
		self.recent_story_memory: List[str] = []
		self.learned_event_count: int = 0
		self.personality_prior: Dict[str, float] = {}
		self.boldness_norm: float = 0.55
		self.talkative_norm: float = 0.55
		self.gluttony_norm: float = 0.55
		self.favorite_spot: str = "desk_right"

		# 執行期短期記憶（不需寫死進存檔）
		self.active_arc: Optional[ActiveBehaviorArc] = None
		self.pending_reinforcement: Optional[PendingReinforcement] = None

		if isinstance(state_dict, dict):
			self.load_dict(state_dict)
		if profile is not None:
			self.seed_from_profile(profile)

	def seed_from_profile(self, profile) -> Dict[str, float]:
		"""依貓咪先天基因、結構化小習慣與最愛角落計算行為先驗偏置，絕不修改線上學習權重。"""
		playful_off = (float(getattr(profile, "initial_playful", 50)) - 50.0) / 100.0
		clingy_off = (float(getattr(profile, "initial_clingy", 50)) - 50.0) / 100.0
		tsundere_off = (float(getattr(profile, "initial_tsundere", 50)) - 50.0) / 100.0
		talkative_val = float(getattr(profile, "talkative", 55))
		boldness_val = float(getattr(profile, "boldness", 55))
		gluttony_val = float(getattr(profile, "gluttony", 55))
		talkative_off = (talkative_val - 50.0) / 100.0
		boldness_off = (boldness_val - 50.0) / 100.0
		gluttony_off = (gluttony_val - 50.0) / 100.0

		self.boldness_norm = _clamp_float(boldness_val / 100.0, 0.1, 0.95)
		self.talkative_norm = _clamp_float(talkative_val / 100.0, 0.1, 0.95)
		self.gluttony_norm = _clamp_float(gluttony_val / 100.0, 0.1, 0.95)
		self.favorite_spot = str(getattr(profile, "favorite_spot", "desk_right") or "desk_right")

		priors: Dict[str, float] = {intent: 0.0 for intent in INTENT_IDS}
		priors["seek_food_water"] += gluttony_off * 1.10
		priors["solicit_attention"] += talkative_off * 0.85 + clingy_off * 0.35 - tsundere_off * 0.60
		priors["cling_quiet"] += clingy_off * 0.75 - talkative_off * 0.45
		priors["groom_relax"] += tsundere_off * 0.45 - talkative_off * 0.40
		priors["patrol_room"] += boldness_off * 0.60
		priors["window_stalk"] += boldness_off * 0.55 + tsundere_off * 0.30
		priors["mischief_test"] += boldness_off * 0.65 + playful_off * 0.30
		priors["solo_play"] += playful_off * 0.70
		priors["deep_nap"] += max(0.0, -boldness_off) * 0.55
		priors["warm_spot"] += max(0.0, -boldness_off) * 0.35
		priors["loaf_watch"] += clingy_off * 0.45 - playful_off * 0.25
		priors["stretch_shift"] += max(0.0, -playful_off) * 0.30
		priors["invite_play"] += playful_off * 0.60 + talkative_off * 0.35 + boldness_off * 0.25 - tsundere_off * 0.40

		habit_spec = getattr(profile, "habit_spec", None)
		if habit_spec is not None:
			for intent, delta in getattr(habit_spec, "intent_priors", ()):
				if intent in priors:
					priors[intent] += float(delta)

		spot_to_intent = {
			"window_sill": "window_stalk",
			"lap": "cling_quiet",
			"cardboard_box": "deep_nap",
			"scratch_post": "solo_play",
			"pc_vent": "warm_spot",
			"food_bowl": "seek_food_water",
		}
		fav_intent = spot_to_intent.get(self.favorite_spot)
		if fav_intent and fav_intent in priors:
			priors[fav_intent] += 0.30

		self.personality_prior = {
			intent: round(_clamp_float(val, -0.90, 0.95), 4)
			for intent, val in priors.items()
		}
		return dict(self.personality_prior)

	def _now(self) -> float:
		"""取得目前時間戳（單元測試可注入虛擬時鐘）。"""
		return float(self.clock()) if self.clock is not None else 0.0

	def to_dict(self) -> Dict[str, object]:
		"""將貓腦情緒餘韻、線上學習權重與 24 小時作息記憶序列化為可存檔的字典。"""
		return {
			"wariness": round(self.wariness, 4),
			"curiosity": round(self.curiosity, 4),
			"attachment_glow": round(self.attachment_glow, 4),
			"last_drive_ts": self.last_drive_ts,
			"last_intent": self.last_intent,
			"online_weights": [[round(val, 4) for val in row] for row in self.online_weights],
			"hourly_interaction_ema": [round(val, 4) for val in self.hourly_interaction_ema],
			"hourly_feed_ema": [round(val, 4) for val in self.hourly_feed_ema],
			"recent_intents": list(self.recent_intents[-8:]),
			"recent_story_memory": list(self.recent_story_memory[-5:]),
			"learned_event_count": self.learned_event_count,
		}

	def load_dict(self, data: Dict[str, object]) -> None:
		"""從 JSON 存檔安全還原貓腦記憶，欄位異常或舊版缺漏時會自動補回安全值。"""
		self.wariness = _clamp_float(float(data.get("wariness", 0.0)))
		self.curiosity = _clamp_float(float(data.get("curiosity", 0.25)))
		self.attachment_glow = _clamp_float(float(data.get("attachment_glow", 0.20)))
		self.last_drive_ts = float(data.get("last_drive_ts", self._now()))
		last_intent = str(data.get("last_intent", "groom_relax"))
		self.last_intent = last_intent if last_intent in INTENT_TO_INDEX else "groom_relax"
		self.learned_event_count = max(0, int(data.get("learned_event_count", 0)))

		raw_ow = data.get("online_weights")
		loaded_ow = _default_online_weights()
		if isinstance(raw_ow, list):
			for i in range(min(len(INTENT_IDS), len(raw_ow))):
				row = raw_ow[i]
				if isinstance(row, list):
					for j in range(min(16, len(row))):
						loaded_ow[i][j] = _clamp_float(float(row[j]), -1.2, 1.2)
		self.online_weights = loaded_ow

		raw_inter = data.get("hourly_interaction_ema")
		if isinstance(raw_inter, list) and len(raw_inter) == 24:
			self.hourly_interaction_ema = [_clamp_float(float(v), 0.0, 1.0) for v in raw_inter]

		raw_feed = data.get("hourly_feed_ema")
		if isinstance(raw_feed, list) and len(raw_feed) == 24:
			self.hourly_feed_ema = [_clamp_float(float(v), 0.0, 1.0) for v in raw_feed]

		raw_intents = data.get("recent_intents")
		if isinstance(raw_intents, list):
			self.recent_intents = [str(it) for it in raw_intents if str(it) in INTENT_TO_INDEX][-8:]

		raw_stories = data.get("recent_story_memory")
		if isinstance(raw_stories, list):
			self.recent_story_memory = [str(s) for s in raw_stories if s][-5:]

	def decay_drives(self, now_ts: Optional[float] = None) -> None:
		"""依實際經過秒數做指數衰減，讓戒心與激動像真實生理情緒一樣慢慢平復。"""
		now = self._now() if now_ts is None else now_ts
		dt = max(0.0, now - self.last_drive_ts)
		self.last_drive_ts = now
		if dt <= 0.0:
			return
		# 膽小貓被嚇到後的戒心消退較慢；膽大貓很快就忘記了
		wariness_half_life = max(180.0, self.WARINESS_HALF_LIFE * (1.30 - 0.55 * self.boldness_norm))
		self.wariness = _clamp_float(self.wariness * (0.5 ** (dt / wariness_half_life)))
		# 好奇心會慢慢回到 0.18 的日常基準線
		cur_factor = 0.5 ** (dt / self.CURIOSITY_HALF_LIFE)
		self.curiosity = _clamp_float(0.18 + (self.curiosity - 0.18) * cur_factor)
		attachment_factor = 0.5 ** (dt / self.ATTACHMENT_HALF_LIFE)
		self.attachment_glow = _clamp_float(0.15 + (self.attachment_glow - 0.15) * attachment_factor)

	def observe_stimulus(self, kind: str, intensity: float = 1.0, now_ts: Optional[float] = None) -> None:
		"""把外在刺激（被嚇到、被溫柔撫摸、切換視窗等）轉換為內在情緒餘韻。"""
		now = self._now() if now_ts is None else now_ts
		self.decay_drives(now)
		power = _clamp_float(intensity, 0.1, 1.5)
		wary_mult = 1.22 if self.boldness_norm < 0.45 else (0.82 if self.boldness_norm > 0.65 else 1.0)
		curiosity_mult = 1.20 if self.boldness_norm > 0.60 else 1.0

		if kind in ("belly_trap", "bite_warning", "startle"):
			self.wariness = _clamp_float(self.wariness + 0.52 * power * wary_mult)
			self.attachment_glow = _clamp_float(self.attachment_glow - 0.18 * power)
		elif kind == "shout_stop":
			self.wariness = _clamp_float(self.wariness + 0.34 * power * wary_mult)
		elif kind in ("chin_pet", "cuddle", "whisper", "treat"):
			self.wariness = _clamp_float(self.wariness - 0.28 * power)
			self.attachment_glow = _clamp_float(self.attachment_glow + 0.28 * power)
		elif kind in ("affection", "boop", "feed"):
			self.wariness = _clamp_float(self.wariness - 0.16 * power)
			self.attachment_glow = _clamp_float(self.attachment_glow + 0.20 * power)
		elif kind == "app_switch":
			self.curiosity = _clamp_float(self.curiosity + 0.18 * power * curiosity_mult)
		elif kind in ("notification", "usb_or_trash"):
			self.curiosity = _clamp_float(self.curiosity + 0.32 * power * curiosity_mult)

	def build_features(self, snapshot: Dict[str, object], now_ts: Optional[float] = None) -> List[float]:
		"""把世界物理量、貓咪性格、感官刺激與時段習慣壓縮成神經網路需要的 16 維特徵向量。"""
		now = self._now() if now_ts is None else now_ts
		self.decay_drives(now)

		satiety = float(snapshot.get("satiety", 70))
		energy = float(snapshot.get("energy", 70))
		mood = float(snapshot.get("mood", 70))
		playful = float(snapshot.get("playful", 55))
		clingy = float(snapshot.get("clingy", 55))
		tsundere = float(snapshot.get("tsundere", 45))
		last_interaction_ts = float(snapshot.get("last_interaction_ts", now))
		weather = str(snapshot.get("weather", "sunny"))
		hour = int(snapshot.get("hour", 12)) % 24
		pc_warm = bool(snapshot.get("pc_heat_warm", False))
		sun_spot = snapshot.get("sunlight_spot")
		owner_busy = bool(snapshot.get("owner_busy", False))
		food_bowl = float(snapshot.get("food_bowl_level", 100))
		water_bowl = float(snapshot.get("water_bowl_level", 100))
		cup_knocked = bool(snapshot.get("desk_cup_knocked", False))

		hunger = _clamp_float((100.0 - satiety) / 100.0)
		fatigue = _clamp_float((100.0 - energy) / 100.0)
		arousal = _clamp_float(energy / 100.0)
		away_sec = max(0.0, now - last_interaction_ts)
		loneliness = _clamp_float(away_sec / 1800.0)
		warmth_pull = 0.0
		if pc_warm:
			warmth_pull += 0.60
		if sun_spot:
			warmth_pull += 0.55
		warmth_pull = _clamp_float(warmth_pull)

		rain_or_night = 0.0
		if weather in ("rainy", "cozy_winter"):
			rain_or_night += 0.60
		if hour >= 22 or hour <= 5:
			rain_or_night += 0.50
		rain_or_night = _clamp_float(rain_or_night)

		bowl_or_cup = 0.20
		if food_bowl <= 25 or water_bowl <= 25:
			bowl_or_cup += 0.55
		if not cup_knocked and energy >= 55:
			bowl_or_cup += 0.30
		bowl_or_cup = _clamp_float(bowl_or_cup)

		habit_hour_bias = _clamp_float(
			max(self.hourly_interaction_ema[hour], self.hourly_feed_ema[hour] * 1.2)
		)

		return [
			hunger,
			fatigue,
			arousal,
			loneliness,
			self.curiosity,
			self.wariness,
			self.attachment_glow,
			_clamp_float(mood / 100.0),
			_clamp_float(playful / 100.0),
			_clamp_float(clingy / 100.0),
			_clamp_float(tsundere / 100.0),
			warmth_pull,
			rain_or_night,
			1.0 if owner_busy else 0.0,
			bowl_or_cup,
			habit_hour_bias,
		]

	def _build_arc_for_intent(
		self,
		intent: str,
		cat_name: str,
		snapshot: Dict[str, object],
	) -> List[ArcStep]:
		"""把神經網路選出的抽象意圖，展開成 3 到 4 個細緻真實的連續微動作階段。"""
		weather = str(snapshot.get("weather", "sunny"))
		pc_warm = bool(snapshot.get("pc_heat_warm", False))
		sun_spot = snapshot.get("sunlight_spot")
		food_bowl = float(snapshot.get("food_bowl_level", 100))
		water_bowl = float(snapshot.get("water_bowl_level", 100))
		cup_knocked = bool(snapshot.get("desk_cup_knocked", False))
		bell_ball_spot = str(snapshot.get("bell_ball_spot", "desk_left"))
		safe_mischief = bool(snapshot.get("allow_mischief", False))

		if intent == "deep_nap":
			fav = self.favorite_spot if self.favorite_spot in ("lap", "cardboard_box", "window_sill", "desk_right", "pc_vent") else None
			if fav and self.rng.random() < 0.60:
				nest_spot = fav
			else:
				nest_spot = "cardboard_box" if self.rng.random() < 0.45 else "lap"
			variants = [
				[
					ArcStep(
						stage_name="circle_nest",
						delay_sec=0.0,
						target_spot=nest_spot,
						cue="knead_blanket",
						move_cue="paw_steps",
						gain_scale=0.52,
						story_line=_("{name}踩了幾下軟軟的角落，轉了兩圈找好睡覺姿勢。").format(name=cat_name),
					),
					ArcStep(
						stage_name="settle_sigh",
						delay_sec=6.0,
						target_spot=nest_spot,
						cue="sleepy_sigh",
						gain_scale=0.48,
						energy_delta=4,
					),
					ArcStep(
						stage_name="dream_breathe",
						delay_sec=11.0,
						target_spot=nest_spot,
						cue="purr_soft",
						gain_scale=0.32,
						use_ambient_track=True,
						mood_delta=2,
						energy_delta=8,
						enters_rest_mode="sleeping",
					),
				],
				[
					ArcStep(
						stage_name="tuck_paws",
						delay_sec=0.0,
						target_spot=nest_spot,
						cue="tuck_blanket",
						move_cue="paw_steps",
						gain_scale=0.50,
						story_line=_("{name}把四隻腳收進肚皮底下，縮成一顆圓滾滾烤吐司。").format(name=cat_name),
					),
					ArcStep(
						stage_name="deep_sleep_sigh",
						delay_sec=8.0,
						target_spot=nest_spot,
						cue="sleepy_sigh",
						gain_scale=0.44,
						mood_delta=2,
						energy_delta=8,
						enters_rest_mode="sleeping",
					),
				],
				[
					ArcStep(
						stage_name="box_snuggle",
						delay_sec=0.0,
						target_spot="cardboard_box",
						cue="cardboard_rustle",
						move_cue="paw_steps",
						gain_scale=0.50,
						story_line=_("{name}鑽進紙箱裡像液體一樣攤平，準備好好補眠。").format(name=cat_name),
					),
					ArcStep(
						stage_name="sleep_mumble",
						delay_sec=9.0,
						target_spot="cardboard_box",
						cue="meow_lazy",
						gain_scale=0.36,
						use_ambient_track=True,
						energy_delta=9,
						enters_rest_mode="sleeping",
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "groom_relax":
			fav = self.favorite_spot if self.favorite_spot in ("lap", "cardboard_box", "window_sill", "desk_right", "pc_vent") else None
			spot = fav if (fav and self.rng.random() < 0.55) else str(snapshot.get("current_spot", "desk_right"))
			variants = [
				[
					ArcStep(
						stage_name="lick_paw",
						delay_sec=0.0,
						target_spot=spot,
						cue="paw_lick",
						gain_scale=0.55,
						story_line=_("{name}坐下來低頭仔細舔了舔前腳掌。").format(name=cat_name),
					),
					ArcStep(
						stage_name="face_wash",
						delay_sec=5.5,
						target_spot=spot,
						cue="ambient_groom",
						gain_scale=0.50,
					),
					ArcStep(
						stage_name="shake_done",
						delay_sec=6.5,
						target_spot=spot,
						cue="head_shake",
						gain_scale=0.52,
						mood_delta=2,
					),
				],
				[
					ArcStep(
						stage_name="tail_groom",
						delay_sec=0.0,
						target_spot=spot,
						cue="ambient_groom",
						gain_scale=0.52,
						story_line=_("{name}把尾巴抱進懷裡，一路從尾根順毛舔到尾尖。").format(name=cat_name),
					),
					ArcStep(
						stage_name="tiny_hiccup",
						delay_sec=6.0,
						target_spot=spot,
						cue="cat_hiccup",
						gain_scale=0.48,
						mood_delta=2,
					),
				],
				[
					ArcStep(
						stage_name="ear_scratch",
						delay_sec=0.0,
						target_spot=spot,
						cue="head_shake",
						gain_scale=0.50,
						story_line=_("{name}用後腳抓了兩下耳朵後面，舒服得瞇起眼睛。").format(name=cat_name),
					),
					ArcStep(
						stage_name="relax_sigh",
						delay_sec=5.5,
						target_spot=spot,
						cue="sleepy_sigh",
						gain_scale=0.46,
						mood_delta=2,
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "warm_spot":
			target = "pc_vent" if pc_warm else (str(sun_spot) if sun_spot else "window_sill")
			return [
				ArcStep(
					stage_name="approach_warmth",
					delay_sec=0.0,
					target_spot=target,
					cue="paw_steps",
					move_cue="paw_steps",
					gain_scale=0.55,
					story_line=_("{name}聞到暖暖的溫度，小步靠過去趴好。").format(name=cat_name),
				),
				ArcStep(
					stage_name="stretch_bask",
					delay_sec=5.0,
					target_spot=target,
					cue="stretch_yawn",
					gain_scale=0.58,
					mood_delta=2,
				),
				ArcStep(
					stage_name="cozy_purr",
					delay_sec=8.0,
					target_spot=target,
					cue="purr_soft",
					gain_scale=0.35,
					use_ambient_track=True,
					energy_delta=4,
				),
			]

		if intent == "patrol_room":
			spots = ["cardboard_box", "desk_left", "scratch_post"]
			s1 = self.rng.choice(spots)
			s2 = self.rng.choice([s for s in spots if s != s1])
			variants = [
				[
					ArcStep(
						stage_name="sniff_corner",
						delay_sec=0.0,
						target_spot=s1,
						cue="cardboard_rustle" if s1 == "cardboard_box" else "trash_rustle",
						move_cue="paw_steps",
						gain_scale=0.58,
						story_line=_("{name}豎起尾巴開始巡邏房間角落，到處聞一聞。").format(name=cat_name),
					),
					ArcStep(
						stage_name="inspect_second_spot",
						delay_sec=6.5,
						target_spot=s2,
						cue="scratch_post" if s2 == "scratch_post" else "paw_steps",
						move_cue="paw_steps",
						gain_scale=0.55,
					),
					ArcStep(
						stage_name="patrol_report",
						delay_sec=6.0,
						target_spot=s2,
						cue="trill_greet",
						gain_scale=0.52,
						energy_delta=-2,
					),
				],
				[
					ArcStep(
						stage_name="check_trash",
						delay_sec=0.0,
						target_spot="desk_left",
						cue="trash_rustle",
						move_cue="paw_steps",
						gain_scale=0.54,
						story_line=_("{name}繞去資源回收筒與水碗旁邊巡視了一圈。").format(name=cat_name),
					),
					ArcStep(
						stage_name="hop_back_desk",
						delay_sec=6.0,
						target_spot="desk_right",
						cue="jump_desk",
						move_cue="paw_steps",
						gain_scale=0.52,
						energy_delta=-2,
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "window_stalk":
			outside_cue = "soft_rain" if weather == "rainy" else "chirp_ekekek"
			variants = [
				[
					ArcStep(
						stage_name="hop_to_sill",
						delay_sec=0.0,
						target_spot="window_sill",
						cue="jump_desk",
						move_cue="paw_steps",
						gain_scale=0.62,
						story_line=_("{name}輕巧跳上窗台，壓低身體盯著窗外動靜。").format(name=cat_name),
					),
					ArcStep(
						stage_name="lock_target",
						delay_sec=4.5,
						target_spot="window_sill",
						cue=outside_cue,
						gain_scale=0.58 if outside_cue != "soft_rain" else 0.35,
						use_ambient_track=(outside_cue == "soft_rain"),
					),
					ArcStep(
						stage_name="tap_glass",
						delay_sec=7.5,
						target_spot="window_sill",
						cue="door_scratch" if weather != "rainy" else "tail_thump",
						gain_scale=0.50,
						mood_delta=2,
						energy_delta=-2,
					),
				],
				[
					ArcStep(
						stage_name="sniff_window_breeze",
						delay_sec=0.0,
						target_spot="window_sill",
						cue="paw_steps",
						move_cue="paw_steps",
						gain_scale=0.55,
						story_line=_("{name}把小鼻子貼到窗縫聞外面的風，鬍鬚一抖一抖的。").format(name=cat_name),
					),
					ArcStep(
						stage_name="window_sneeze",
						delay_sec=5.5,
						target_spot="window_sill",
						cue="cat_sneeze" if weather != "rainy" else "soft_rain",
						gain_scale=0.52,
						mood_delta=2,
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "solo_play":
			variants = [
				[
					ArcStep(
						stage_name="stalk_toy",
						delay_sec=0.0,
						target_spot=bell_ball_spot,
						cue="paw_steps",
						move_cue="paw_steps",
						gain_scale=0.60,
						story_line=_("{name}盯上鈴鐺球，鬼祟放低身體準備出爪。").format(name=cat_name),
					),
					ArcStep(
						stage_name="pounce_roll",
						delay_sec=4.0,
						target_spot="desk_right" if bell_ball_spot != "desk_right" else "desk_left",
						cue="ball_roll",
						move_cue="paw_dash",
						gain_scale=0.70,
						mood_delta=3,
						energy_delta=-5,
					),
					ArcStep(
						stage_name="catch_breath",
						delay_sec=7.0,
						target_spot="scratch_post",
						cue="paw_lick",
						move_cue="paw_steps",
						gain_scale=0.50,
					),
				],
				[
					ArcStep(
						stage_name="dive_into_bag",
						delay_sec=0.0,
						target_spot="cardboard_box",
						cue="bag_roll",
						move_cue="paw_dash",
						gain_scale=0.64,
						story_line=_("{name}一頭鑽進紙箱與小袋子裡自己探險滾成一團！").format(name=cat_name),
					),
					ArcStep(
						stage_name="box_rustle",
						delay_sec=5.0,
						target_spot="cardboard_box",
						cue="cardboard_rustle",
						gain_scale=0.58,
						mood_delta=3,
						energy_delta=-4,
					),
				],
				[
					ArcStep(
						stage_name="clumsy_chase",
						delay_sec=0.0,
						target_spot="desk_left",
						cue="clumsy_slip",
						move_cue="paw_dash",
						gain_scale=0.60,
						story_line=_("{name}對著一粒小灰塵猛撲結果腳滑了一下，立刻假裝舔毛掩飾尷尬。").format(name=cat_name),
					),
					ArcStep(
						stage_name="act_innocent",
						delay_sec=4.5,
						target_spot="desk_left",
						cue="paw_lick",
						gain_scale=0.48,
						mood_delta=2,
						energy_delta=-3,
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "seek_food_water":
			if food_bowl >= 15 and float(snapshot.get("satiety", 70)) <= 65:
				return [
					ArcStep(
						stage_name="walk_to_bowl",
						delay_sec=0.0,
						target_spot="food_bowl",
						cue="bowl_clink",
						move_cue="paw_steps",
						gain_scale=0.58,
						story_line=_("{name}肚子有點餓，自己走去飯碗旁邊看看。").format(name=cat_name),
					),
					ArcStep(
						stage_name="crunch_kibble",
						delay_sec=4.0,
						target_spot="food_bowl",
						cue="eat_crunch",
						gain_scale=0.66,
						mood_delta=3,
					),
					ArcStep(
						stage_name="drink_after_meal",
						delay_sec=7.0,
						target_spot="water_bowl",
						cue="drink_lap",
						move_cue="paw_steps",
						gain_scale=0.58,
					),
				]
			if water_bowl >= 15:
				return [
					ArcStep(
						stage_name="walk_to_water",
						delay_sec=0.0,
						target_spot="water_bowl",
						cue="paw_steps",
						move_cue="paw_steps",
						gain_scale=0.52,
						story_line=_("{name}走去左邊水碗旁聞了聞水面。").format(name=cat_name),
					),
					ArcStep(
						stage_name="lap_water",
						delay_sec=4.0,
						target_spot="water_bowl",
						cue="drink_lap",
						gain_scale=0.60,
					),
					ArcStep(
						stage_name="shake_whiskers",
						delay_sec=6.0,
						target_spot="water_bowl",
						cue="head_shake",
						gain_scale=0.48,
					),
				]
			return [
				ArcStep(
					stage_name="check_empty_bowl",
					delay_sec=0.0,
					target_spot="food_bowl",
					cue="bowl_clink",
					move_cue="paw_steps",
					gain_scale=0.68,
					story_line=_("{name}在空的飯碗旁輕輕撥了一下碗邊。").format(name=cat_name),
				),
				ArcStep(
					stage_name="look_back_meow",
					delay_sec=4.5,
					target_spot="food_bowl",
					cue="meow_complain",
					gain_scale=0.62,
				),
			]

		if intent == "cling_quiet":
			return [
				ArcStep(
					stage_name="sneak_closer",
					delay_sec=0.0,
					target_spot="desk_left",
					cue="paw_steps",
					move_cue="paw_steps",
					gain_scale=0.48,
					story_line=_("{name}躡手躡腳靠過來，不想吵到你但想離你近一點。").format(name=cat_name),
				),
				ArcStep(
					stage_name="curl_beside_hand",
					delay_sec=5.0,
					target_spot="lap",
					cue="nuzzle_purr",
					move_cue="jump_desk",
					gain_scale=0.46,
					mood_delta=2,
				),
				ArcStep(
					stage_name="steady_company",
					delay_sec=7.0,
					target_spot="lap",
					cue="purr_soft",
					gain_scale=0.34,
					use_ambient_track=True,
				),
			]

		if intent == "solicit_attention":
			return [
				ArcStep(
					stage_name="trot_over",
					delay_sec=0.0,
					target_spot="desk_right",
					cue="trill_greet",
					move_cue="paw_steps",
					gain_scale=0.66,
					story_line=_("{name}「布嚕！」一聲小跑步湊到桌邊歪頭看你。").format(name=cat_name),
				),
				ArcStep(
					stage_name="gentle_nudge",
					delay_sec=6.0,
					target_spot="lap",
					cue="meow_curious",
					gain_scale=0.62,
				),
				ArcStep(
					stage_name="wait_expectantly",
					delay_sec=8.0,
					target_spot="lap",
					cue="purr_soft",
					gain_scale=0.48,
				),
			]

		if intent == "loaf_watch":
			spot = self.favorite_spot if self.favorite_spot in ("lap", "desk_right", "desk_left") else "desk_right"
			variants = [
				[
					ArcStep(
						stage_name="tuck_into_loaf",
						delay_sec=0.0,
						target_spot=spot,
						cue="tuck_blanket",
						gain_scale=0.42,
						story_line=_("{name}把前爪收進胸前變成一條小麵包，安靜趴在旁邊偷看你。").format(name=cat_name),
					),
					ArcStep(
						stage_name="slow_blink_purr",
						delay_sec=7.0,
						target_spot=spot,
						cue="purr_soft",
						gain_scale=0.32,
						use_ambient_track=True,
						mood_delta=2,
						enters_rest_mode="lounging",
					),
				],
				[
					ArcStep(
						stage_name="ear_twitch_listen",
						delay_sec=0.0,
						target_spot="desk_left",
						cue="collar_bell",
						gain_scale=0.38,
						story_line=_("{name}把下巴饋在桌上放空發呆，耳朵隨著你的操作輕輕動了一下。").format(name=cat_name),
					),
					ArcStep(
						stage_name="quiet_sigh",
						delay_sec=8.0,
						target_spot="desk_left",
						cue="sleepy_sigh",
						gain_scale=0.34,
						use_ambient_track=True,
						enters_rest_mode="lounging",
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "stretch_shift":
			target = self.favorite_spot if self.favorite_spot in ("lap", "cardboard_box", "window_sill", "desk_right") else "desk_right"
			variants = [
				[
					ArcStep(
						stage_name="big_stretch",
						delay_sec=0.0,
						target_spot=str(snapshot.get("current_spot", "desk_right")),
						cue="stretch_yawn",
						gain_scale=0.52,
						story_line=_("{name}拉長腰身大大伸了一個懶腰，還順便打個小哈欠。").format(name=cat_name),
					),
					ArcStep(
						stage_name="sip_and_settle",
						delay_sec=5.5,
						target_spot="water_bowl" if water_bowl >= 20 else target,
						cue="drink_lap" if water_bowl >= 20 else "purr_soft",
						move_cue="paw_steps",
						gain_scale=0.48,
						mood_delta=2,
					),
				],
				[
					ArcStep(
						stage_name="knead_shift",
						delay_sec=0.0,
						target_spot=target,
						cue="knead_blanket",
						move_cue="paw_steps",
						gain_scale=0.48,
						story_line=_("{name}換了個更舒服的角落踩兩下踏墊，重新找好位置趴下。").format(name=cat_name),
					),
					ArcStep(
						stage_name="settle_purr",
						delay_sec=6.5,
						target_spot=target,
						cue="purr_soft",
						gain_scale=0.34,
						use_ambient_track=True,
						mood_delta=2,
					),
				],
			]
			return self.rng.choice(variants)

		if intent == "invite_play":
			variants = [
				[
					ArcStep(
						stage_name="nudge_ball_over",
						delay_sec=0.0,
						target_spot="desk_right",
						cue="ball_roll",
						move_cue="paw_steps",
						gain_scale=0.66,
						story_line=_("{name}用鼻子把鈴鐺球一路頂到你手邊，「叮」一聲停下來看著你！").format(name=cat_name),
					),
					ArcStep(
						stage_name="expectant_trill",
						delay_sec=3.5,
						target_spot="desk_right",
						cue="trill_greet",
						gain_scale=0.62,
						triggers_play_invite=True,
					),
				],
				[
					ArcStep(
						stage_name="bring_feather",
						delay_sec=0.0,
						target_spot="lap",
						cue="wand_swish",
						move_cue="jump_desk",
						gain_scale=0.62,
						story_line=_("{name}叼著小玩具跳上桌邊輕輕放下，尾巴高高翹起想邀你丟一球！").format(name=cat_name),
					),
					ArcStep(
						stage_name="invite_chirp",
						delay_sec=3.5,
						target_spot="lap",
						cue="meow_happy",
						gain_scale=0.60,
						triggers_play_invite=True,
					),
				],
			]
			return self.rng.choice(variants)

		# mischief_test：只有安全允許且桌邊有東西時，才可能觸發真正 1.5 秒可喊停的推杯測試
		return [
			ArcStep(
				stage_name="creep_toward_desk_edge",
				delay_sec=0.0,
				target_spot="desk_right",
				cue="paw_steps",
				move_cue="paw_steps",
				gain_scale=0.55,
				story_line=_("{name}悄悄溜到書桌右邊，眼神瞄著桌邊角落。").format(name=cat_name),
			),
			ArcStep(
				stage_name="test_paw_tap",
				delay_sec=5.0,
				target_spot="desk_right",
				cue="cup_telegraph",
				gain_scale=0.65,
				triggers_cup_mischief=(safe_mischief and not cup_knocked),
			),
			ArcStep(
				stage_name="pretend_innocent",
				delay_sec=8.0,
				target_spot="desk_right",
				cue="paw_lick",
				gain_scale=0.48,
			),
		]

	def start_new_arc(
		self,
		cat_name: str,
		snapshot: Dict[str, object],
		now_ts: Optional[float] = None,
	) -> ActiveBehaviorArc:
		"""由超小神經網路推論選出下一個行為意圖，並展開成連續可打斷的多階段微行為弧。"""
		now = self._now() if now_ts is None else now_ts
		features = self.build_features(snapshot, now)
		allow_mischief = bool(snapshot.get("allow_mischief", False))
		has_warm_spot = bool(snapshot.get("pc_heat_warm", False) or snapshot.get("sunlight_spot"))
		raw_allowed = snapshot.get("allowed_intents")
		allowed_intents = list(raw_allowed) if isinstance(raw_allowed, (list, tuple, set)) else None

		intent, _probs = self.policy.sample_intent(
			features=features,
			prev_intent=self.last_intent,
			online_weights=self.online_weights,
			recent_intents=self.recent_intents,
			allow_mischief=allow_mischief,
			has_warm_spot=has_warm_spot,
			rng=self.rng,
			personality_bias=self.personality_prior,
			allowed_intents=allowed_intents,
		)
		steps = self._build_arc_for_intent(intent, cat_name, snapshot)

		# 設定每一微步的絕對觸發時間，第 0 步於下一輪或立刻（now）起跑
		first_delay = steps[0].delay_sec if steps else 0.0
		arc = ActiveBehaviorArc(
			intent=intent,
			steps=steps,
			step_index=0,
			next_step_ts=now + first_delay,
			started_ts=now,
			context_features=features,
		)
		self.active_arc = arc
		self.last_intent = intent
		self.recent_intents.append(intent)
		if len(self.recent_intents) > 8:
			self.recent_intents = self.recent_intents[-8:]

		# 啟動 45 秒制約觀察視窗，看看主人待會兒會不會給回應
		self.pending_reinforcement = PendingReinforcement(
			intent=intent,
			features=features,
			started_ts=now,
			reinforced=False,
		)
		return arc

	def _apply_weight_update(self, intent: str, features: Sequence[float], reward: float) -> None:
		"""用最輕量的策略梯度規則更新 10x16 線上殘差權重，讓貓慢慢養成專屬習慣。"""
		idx = INTENT_TO_INDEX.get(intent)
		if idx is None:
			return
		row = self.online_weights[idx]
		for j in range(min(16, len(features))):
			row[j] = _clamp_float(row[j] + self.LEARNING_RATE * reward * float(features[j]), -1.2, 1.2)
		self.learned_event_count += 1

	def poll_arc_step(self, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""檢查進行中的微行為弧是不是該演下一步了，並順便結算逾時未理會的自然消退。"""
		now = self._now() if now_ts is None else now_ts

		# 如果牠主動討關注或搞怪超過 45 秒你完全沒理牠，微幅下調該情境權重（自然消退）
		if (
			self.pending_reinforcement is not None
			and not self.pending_reinforcement.reinforced
			and (now - self.pending_reinforcement.started_ts) >= self.REINFORCE_WINDOW_SEC
		):
			pending = self.pending_reinforcement
			pending.reinforced = True
			if pending.intent in ("solicit_attention", "mischief_test"):
				self._apply_weight_update(pending.intent, pending.features, reward=-0.12)

		arc = self.active_arc
		if arc is None:
			return None
		if arc.step_index >= len(arc.steps):
			self.active_arc = None
			return None
		if now < arc.next_step_ts:
			return None

		step = arc.steps[arc.step_index]
		arc.step_index += 1
		is_last = arc.step_index >= len(arc.steps)
		if is_last:
			summary = step.story_line or INTENT_LABELS.get(arc.intent, "")
			if summary:
				self.recent_story_memory.append(summary)
				if len(self.recent_story_memory) > 5:
					self.recent_story_memory = self.recent_story_memory[-5:]
			self.active_arc = None
		else:
			next_step = arc.steps[arc.step_index]
			arc.next_step_ts = now + max(1.0, next_step.delay_sec)
			if step.story_line:
				self.recent_story_memory.append(step.story_line)
				if len(self.recent_story_memory) > 5:
					self.recent_story_memory = self.recent_story_memory[-5:]

		return {
			"intent": arc.intent,
			"step": step,
			"is_first": (arc.step_index == 1),
			"is_last": is_last,
		}

	def on_user_interaction(
		self,
		action: str,
		hour: int = 12,
		now_ts: Optional[float] = None,
	) -> Dict[str, object]:
		"""在主人互動瞬間同時完成三件事：記錄作息習慣、結算制約學習、處理行為打斷反應。"""
		now = self._now() if now_ts is None else now_ts
		self.decay_drives(now)

		h = int(hour) % 24
		self.hourly_interaction_ema[h] = _clamp_float(self.hourly_interaction_ema[h] * 0.85 + 0.15)
		if action == "feed_meal":
			self.hourly_feed_ema[h] = _clamp_float(self.hourly_feed_ema[h] * 0.80 + 0.20)

		# 1. 結算 45 秒內的制約強化學習
		positive_actions = {
			"call", "chat", "treat", "feed_meal", "boop", "whisper", "cuddle",
			"pet_head", "pet_chin", "pet_back", "pet_belly", "pat_butt",
		}
		negative_actions = {"shout_stop", "focus_on"}

		learned_delta = 0.0
		if self.pending_reinforcement is not None and not self.pending_reinforcement.reinforced:
			if (now - self.pending_reinforcement.started_ts) <= self.REINFORCE_WINDOW_SEC:
				reward = 0.0
				if action in positive_actions:
					reward = 1.15 if action in ("treat", "pet_chin", "cuddle", "whisper") else 0.90
				elif action in negative_actions:
					reward = -1.10
				if reward != 0.0:
					self._apply_weight_update(
						self.pending_reinforcement.intent,
						self.pending_reinforcement.features,
						reward=reward,
					)
					self.pending_reinforcement.reinforced = True
					learned_delta = reward

		# 2. 檢查是不是打斷了牠正在專心演出的連續行為弧
		feedback: Dict[str, object] = {
			"learned_delta": learned_delta,
			"wariness_before": self.wariness,
			"interrupted_intent": None,
			"wakeup_groggy": False,
			"distracted": False,
			"validated": False,
			"wary_guard": False,
			"flavor_note": "",
		}

		arc = self.active_arc
		if arc is not None:
			cur_intent = arc.intent
			feedback["interrupted_intent"] = cur_intent
			if cur_intent == "deep_nap" and action in ("call", "chat", "pat_butt"):
				feedback["wakeup_groggy"] = True
				feedback["flavor_note"] = _("剛從打盹中迷糊醒來，伸了個小懶腰才看你。")
				self.active_arc = None
			elif cur_intent == "window_stalk" and action in ("call", "chat"):
				feedback["distracted"] = True
				feedback["flavor_note"] = _("本來正緊盯窗外小鳥，被你叫了才轉過耳朵。")
				self.active_arc = None
			elif cur_intent == "solicit_attention" and action in positive_actions:
				feedback["validated"] = True
				feedback["flavor_note"] = _("牠剛湊過來就成功吸引到你，尾巴開心翹得高高的！")
				self.active_arc = None
			elif action in ("treat", "feed_meal", "cuddle", "shout_stop", "focus_on"):
				self.active_arc = None

		# 3. 檢查是否有短期戒心餘韻（剛被嚇到或被兔兔踢後，不會立刻忘記）
		if action in ("pet_head", "pet_back") and self.wariness >= 0.40:
			feedback["wary_guard"] = True

		return feedback

	def get_current_activity_label(self) -> str:
		"""回傳目前正在進行的行為弧或最近記憶，讓面板摘要與聽房間現況更立體。"""
		if self.active_arc is not None:
			return INTENT_LABELS.get(self.active_arc.intent, "")
		if self.recent_story_memory:
			return self.recent_story_memory[-1]
		return ""

	def describe_learned_habits(self, cat_name: str, now_ts: Optional[float] = None) -> str:
		"""把神經網路目前的心思、戒心餘韻與學到的習慣翻譯成直白好懂的話。"""
		now = self._now() if now_ts is None else now_ts
		self.decay_drives(now)

		# 找出目前神經網路最感興趣的前兩個意圖
		wary_txt = _("高（還在提防你）") if self.wariness >= 0.45 else (_("有一點點") if self.wariness >= 0.2 else _("安心放鬆"))
		cur_txt = _("很想探險") if self.curiosity >= 0.55 else _("平靜觀察")

		# 找出線上殘差權重累積最強的偏好行為
		best_intent = ""
		best_score = 0.05
		worst_intent = ""
		worst_score = -0.05
		for idx, intent in enumerate(INTENT_IDS):
			row_sum = sum(self.online_weights[idx])
			if row_sum > best_score:
				best_score = row_sum
				best_intent = intent
			if row_sum < worst_score:
				worst_score = row_sum
				worst_intent = intent

		# 找出主人最常互動的小時
		peak_hour = max(range(24), key=lambda h: self.hourly_interaction_ema[h])
		peak_val = self.hourly_interaction_ema[peak_hour]

		parts: List[str] = [
			_("{name}目前內心狀態：戒心{wary}、好奇心{cur}，現在最像在「{act}」。").format(
				name=cat_name,
				wary=wary_txt,
				cur=cur_txt,
				act=self.get_current_activity_label() or INTENT_LABELS.get(self.last_intent, _("自由發呆")),
			)
		]
		if best_intent:
			parts.append(
				_("牠慢慢學到做「{act}」最能引起你的注意。").format(
					act=INTENT_LABELS.get(best_intent, best_intent),
				)
			)
		if worst_intent:
			parts.append(
				_("也學乖會收斂「{act}」。").format(
					act=INTENT_LABELS.get(worst_intent, worst_intent),
				)
			)
		if peak_val > 0.20:
			parts.append(
				_("牠的作息記憶裡，你最常在 {hour} 點前後陪牠互動。").format(hour=peak_hour)
			)
		parts.append(_("（已累積自主制約學習 {cnt} 次）").format(cnt=self.learned_event_count))
		return "".join(parts)
