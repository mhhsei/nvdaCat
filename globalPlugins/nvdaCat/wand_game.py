"""3D 空間逗貓棒聽覺小遊戲：支援「自由舒壓甩動」與「聽音辨位反應計分戰」雙模式。

玩家只靠聽覺與方向鍵就能跟貓咪玩羽毛逗貓棒：
1. 左、上、右方向鍵分別把逗貓棒甩到房間左邊、中間或右邊，馬上聽見羽毛鈴鐺和貓咪衝過來的立體聲軌跡。
2. 在「反應計分戰」模式中，貓咪潛伏鎖定後會發出撲擊前兆（彈舌喀喀聲），玩家要在 1.4 秒內決定：
   - 按空白鍵：瞬間拉開逗貓棒讓牠撲空打滑（+10 分＋連擊）。
   - 按 Enter 鍵：大方讓牠咬住低吼拔河（+5 分＋超開心）。
3. 在「自由舒壓」模式下完全沒有壓力或失敗，怎麼甩牠都開心追著玩。
"""

from __future__ import annotations

import random
import time
from typing import Callable, Dict, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


LANES: Tuple[str, ...] = ("left", "center", "right")
LANE_COORDS: Dict[str, Tuple[float, float]] = {
	"left": (-2.1, 0.85),
	"center": (0.0, 0.95),
	"right": (2.1, 0.85),
}
LANE_LABELS: Dict[str, str] = {
	"left": _("左邊"),
	"center": _("中間"),
	"right": _("右邊"),
}


class WandGameSession:
	"""管理一場 3D 逗貓棒小遊戲的分數、潛伏撲擊時機與雙模式切換。"""

	POUNCE_WINDOW_SEC = 1.4

	def __init__(
		self,
		cat_name: str,
		voice_pitch: float = 1.0,
		mode: str = "challenge",
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
	):
		self.cat_name = cat_name
		self.voice_pitch = voice_pitch
		self.mode = mode if mode in ("challenge", "chill") else "challenge"
		self.rng = rng or random.Random()
		self.clock = clock or time.monotonic

		self.score: int = 0
		self.combo: int = 0
		self.rounds: int = 0
		self.wand_lane: str = "center"
		self.cat_lane: str = "center"
		self.pounce_deadline_ts: Optional[float] = None
		self.pounce_lane: Optional[str] = None

	def toggle_mode(self) -> str:
		"""切換「聽音辨位計分戰」與「零壓力自由舒壓」模式。"""
		self.mode = "chill" if self.mode == "challenge" else "challenge"
		self.pounce_deadline_ts = None
		self.pounce_lane = None
		return self.mode

	def get_mode_label(self) -> str:
		"""取得目前逗貓棒遊戲模式的白話名稱。"""
		return _("聽音辨位計分戰") if self.mode == "challenge" else _("自由舒壓隨便玩")

	def swish(self, lane: str, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""把羽毛逗貓棒甩向指定方位，讓貓咪追過去或伺機撲擊。"""
		now = self.clock() if now_ts is None else now_ts
		target_lane = lane if lane in LANES else "center"
		start_pos = LANE_COORDS[self.cat_lane]
		target_pos = LANE_COORDS[target_lane]
		self.wand_lane = target_lane
		self.rounds += 1

		if self.mode == "chill":
			self.cat_lane = target_lane
			self.pounce_deadline_ts = None
			self.pounce_lane = None
			return {
				"event": "wand_chill",
				"wand_cue": "wand_swish",
				"cat_cue": "paw_dash",
				"start_pos": start_pos,
				"pos": target_pos,
				"narration": _("{name}開心地追著羽毛衝向{lane}！").format(
					name=self.cat_name,
					lane=LANE_LABELS[target_lane],
				),
			}

		# 計分戰模式：貓咪先逼近並蹲在目標方位準備撲擊，給玩家 1.4 秒反應時間
		self.cat_lane = target_lane
		self.pounce_lane = target_lane
		self.pounce_deadline_ts = now + self.POUNCE_WINDOW_SEC
		return {
			"event": "wand_stalk",
			"wand_cue": "wand_swish",
			"cat_cue": "chirp_ekekek",
			"start_pos": start_pos,
			"pos": target_pos,
			"narration": _("{name}蹲在{lane}盯緊羽毛準備撲過來了！快按空白鍵拉開！").format(
				name=self.cat_name,
				lane=LANE_LABELS[target_lane],
			),
		}

	def pull_away(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""玩家按空白鍵瞬間拉開逗貓棒：抓準時機就讓貓咪打滑加分！"""
		now = self.clock() if now_ts is None else now_ts
		pos = LANE_COORDS[self.cat_lane]
		if self.mode == "chill":
			return {
				"event": "wand_pull_chill",
				"cat_cue": "paw_steps",
				"pos": pos,
				"narration": _("你輕輕把逗貓棒抽高，{name}跟著仰頭跳了一下。").format(name=self.cat_name),
			}

		if self.pounce_deadline_ts is not None and now <= self.pounce_deadline_ts:
			self.pounce_deadline_ts = None
			self.pounce_lane = None
			self.combo += 1
			gained = 10 + min(10, (self.combo - 1) * 2)
			self.score += gained
			return {
				"event": "wand_dodged",
				"cat_cue": "startled_run",
				"pos": pos,
				"gained": gained,
				"narration": _("拉開成功！{name}撲空滑了一跤，加{pts}分，連擊{combo}次！").format(
					name=self.cat_name,
					pts=gained,
					combo=self.combo,
				),
			}

		self.combo = 0
		return {
			"event": "wand_pull_early",
			"cat_cue": "meow_curious",
			"pos": pos,
			"narration": _("還沒撲過來就拉走啦，{name}歪頭看著你。").format(name=self.cat_name),
		}

	def let_catch(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""玩家按 Enter 故意讓貓咪咬住逗貓棒拔河，獲得滿足感與小分數。"""
		self.pounce_deadline_ts = None
		self.pounce_lane = None
		self.score += 5
		pos = LANE_COORDS[self.cat_lane]
		return {
			"event": "wand_tug",
			"cat_cue": "tug_growl",
			"pos": pos,
			"narration": _("{name}咬住羽毛得意地低吼拔河，超有成就感！加5分。").format(name=self.cat_name),
		}

	def poll_timeout(self, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""檢查反應時間是不是已經過了；沒拉開就會被貓咪撲中咬走。"""
		if self.pounce_deadline_ts is None:
			return None
		now = self.clock() if now_ts is None else now_ts
		if now < self.pounce_deadline_ts:
			return None

		self.pounce_deadline_ts = None
		self.pounce_lane = None
		self.combo = 0
		pos = LANE_COORDS[self.cat_lane]
		return {
			"event": "wand_caught",
			"cat_cue": "tug_growl",
			"pos": pos,
			"narration": _("太慢啦！{name}精準撲上來把羽毛咬住了！").format(name=self.cat_name),
		}

	def get_summary(self) -> str:
		"""結束小遊戲時總結這局的分數與遊玩回合數。"""
		if self.rounds == 0:
			return _("收起逗貓棒了，{name}依依不捨地看你一眼。").format(name=self.cat_name)
		return _("逗貓棒遊戲結束！總共玩了{rounds}回合，這次拿到{score}分！").format(
			rounds=self.rounds,
			score=self.score,
		)
