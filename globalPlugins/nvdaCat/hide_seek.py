"""3D 聽音躲貓貓遊戲：貓咪躲進房間某處發出空間悶音或殘響線索，靠雙耳把牠找出來！

玩法很直覺：
1. 遊戲一開始，貓咪會溜去 4 個躲藏點之一（右側紙箱、左前貓抓板後、正前窗簾後或左後水碗角）。
2. 耳機裡會放出帶有真實方位與空間悶音／殘響的提示音。
3. 玩家隨時可按 R 再聽一次線索，用上下方向鍵挑出你猜牠躲在哪裡，按 Enter 抓牠！
4. 共有 3 次猜測機會，找到後貓咪會從該方位開心地跑回你腿上。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Dict, List, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


@dataclass(frozen=True)
class HideSpot:
	"""定義一個躲貓貓藏身點的名稱、3D 座標、聲學空間與專屬聲音線索。"""

	spot_id: str
	label: str
	pos: Tuple[float, float]
	acoustic_env: str
	clue_cues: Tuple[str, ...]


HIDE_SPOTS: Tuple[HideSpot, ...] = (
	HideSpot(
		spot_id="cardboard_box",
		label=_("右側的秘密紙箱裡"),
		pos=(2.0, -0.8),
		acoustic_env="enclosed",
		clue_cues=("cardboard_rustle", "purr_soft"),
	),
	HideSpot(
		spot_id="scratch_post",
		label=_("左前方的貓抓板後面"),
		pos=(-1.9, 1.3),
		acoustic_env="room_reverb",
		clue_cues=("scratch_post", "collar_bell"),
	),
	HideSpot(
		spot_id="window_sill",
		label=_("正前方的窗台窗簾後"),
		pos=(0.3, 2.3),
		acoustic_env="room_reverb",
		clue_cues=("chirp_ekekek", "meow_lazy"),
	),
	HideSpot(
		spot_id="water_bowl",
		label=_("左後方的水碗角落"),
		pos=(-2.2, -1.2),
		acoustic_env="enclosed",
		clue_cues=("paw_lick", "collar_bell"),
	),
)

HIDE_SPOT_MAP: Dict[str, HideSpot] = {spot.spot_id: spot for spot in HIDE_SPOTS}


class HideAndSeekSession:
	"""管理一局 3D 聽音躲貓貓的藏身點、剩餘猜測次數與空間線索重播。"""

	MAX_ATTEMPTS = 3

	def __init__(
		self,
		cat_name: str,
		voice_pitch: float = 1.0,
		target_spot: Optional[str] = None,
		rng: Optional[random.Random] = None,
	):
		self.cat_name = cat_name
		self.voice_pitch = voice_pitch
		self.rng = rng or random.Random()
		if target_spot and target_spot in HIDE_SPOT_MAP:
			self.target = HIDE_SPOT_MAP[target_spot]
		else:
			self.target = self.rng.choice(HIDE_SPOTS)

		self.attempts: int = 0
		self.found: bool = False
		self.finished: bool = False

	def get_spot_choices(self) -> List[Tuple[str, str]]:
		"""回傳給介面清單顯示的所有躲藏位置選項。"""
		return [(spot.spot_id, spot.label) for spot in HIDE_SPOTS]

	def get_clue(self) -> Dict[str, object]:
		"""產生一次 3D 空間聲音線索（包含位置座標與紙箱悶音／房間殘響參數）。"""
		cue = self.rng.choice(self.target.clue_cues)
		return {
			"cue": cue,
			"pos": self.target.pos,
			"acoustic_env": self.target.acoustic_env,
			"narration": _("仔細聽！{name}躲在房間某處發出細微動靜⋯⋯").format(name=self.cat_name),
		}

	def guess_spot(self, spot_id: str) -> Dict[str, object]:
		"""猜測貓咪躲在哪裡，猜中立刻飛奔回你腿上，猜錯會提示剩幾次並再放一次線索。"""
		if self.finished:
			return {
				"outcome": "already_finished",
				"found": self.found,
				"narration": _("這局躲貓貓已經結束囉！"),
			}

		self.attempts += 1
		if spot_id == self.target.spot_id:
			self.found = True
			self.finished = True
			return {
				"outcome": "found_cat",
				"found": True,
				"cue": "welcome_home",
				"start_pos": self.target.pos,
				"pos": (0.0, 0.25),
				"acoustic_env": "intimate",
				"narration": _("被你找到啦！{name}從{spot}跳出來撲回你懷裡！").format(
					name=self.cat_name,
					spot=self.target.label,
				),
			}

		remaining = self.MAX_ATTEMPTS - self.attempts
		if remaining > 0:
			clue = self.get_clue()
			return {
				"outcome": "wrong_guess",
				"found": False,
				"cue": clue["cue"],
				"pos": clue["pos"],
				"acoustic_env": clue["acoustic_env"],
				"narration": _("那裡空空的喔！再聽一次聲音方向，還有{left}次機會。").format(left=remaining),
			}

		self.finished = True
		return {
			"outcome": "revealed",
			"found": False,
			"cue": "meow_happy",
			"start_pos": self.target.pos,
			"pos": (0.0, 0.35),
			"acoustic_env": self.target.acoustic_env,
			"narration": _("找不到嗎？{name}得意地從{spot}走出來亮出小尾巴！").format(
				name=self.cat_name,
				spot=self.target.label,
			),
		}
