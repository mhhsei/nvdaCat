"""3D 你丟我撿聽覺小遊戲：用方向鍵往房間不同角落丟玩具，聽貓咪衝刺撲接與個性化叼回表現。

這個模組專為耳機雙耳空間體驗設計，提供無壓力、高陪伴感的雙向玩耍互動：
1. 三種不同聲學質感的玩具：揉皺小紙團（沙沙響）、清脆鈴鐺球（叮噹滾動）、羽毛小老鼠（咻咻飛撲）。
2. 三個房間投擲方向：左前方、正前方、右前方，搭配起點到終點的 3D 空間移動音軌。
3. 依每隻貓咪的個性（傲嬌度、貪吃度、好動度、膽量）演繹截然不同的撿球反應。
"""

from __future__ import annotations

import random
from typing import Dict, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 三種可輪流替換的玩具：(白話名稱, 丟出與落地音效代號)
FETCH_TOYS: Dict[str, Tuple[str, str]] = {
	"paper_ball": (_("揉皺小紙團"), "trash_rustle"),
	"bell_ball": (_("清脆鈴鐺球"), "ball_roll"),
	"feather_mouse": (_("羽毛小老鼠"), "wand_swish"),
}
FETCH_TOY_IDS: Tuple[str, ...] = ("paper_ball", "bell_ball", "feather_mouse")

# 三個房間 3D 投擲方位：(白話方位, 空間座標 (左右 X, 前後 Y))
FETCH_DIRECTIONS: Dict[str, Tuple[str, Tuple[float, float]]] = {
	"left": (_("左前方角落"), (-2.1, 1.5)),
	"center": (_("房間正前方"), (0.0, 2.3)),
	"right": (_("右前方角落"), (2.1, 1.5)),
}


class FetchGameSession:
	"""管理單場「3D 你丟我撿」小遊戲的玩具切換、投擲方位、個性反應與連擊統計。"""

	def __init__(
		self,
		cat_name: str,
		tsundere: int = 45,
		playful: int = 55,
		gluttony: int = 55,
		boldness: int = 55,
		rng: Optional[random.Random] = None,
	):
		self.cat_name = cat_name
		self.tsundere = int(tsundere)
		self.playful = int(playful)
		self.gluttony = int(gluttony)
		self.boldness = int(boldness)
		self.rng = rng or random.Random()

		self.toy_id: str = "paper_ball"
		self.throws: int = 0
		self.catches: int = 0
		self.streak: int = 0
		self.best_streak: int = 0
		self.finished: bool = False

	@property
	def current_toy_name(self) -> str:
		"""取得目前拿在手上的玩具白話名稱。"""
		return FETCH_TOYS.get(self.toy_id, FETCH_TOYS["paper_ball"])[0]

	def cycle_toy(self) -> Tuple[str, str]:
		"""依序切換下一種不同聲音質感的玩具，回傳 (toy_id, toy_name)。"""
		idx = FETCH_TOY_IDS.index(self.toy_id) if self.toy_id in FETCH_TOY_IDS else 0
		self.toy_id = FETCH_TOY_IDS[(idx + 1) % len(FETCH_TOY_IDS)]
		return self.toy_id, self.current_toy_name

	def throw(self, direction: str = "center") -> Dict[str, object]:
		"""朝指定方位丟出玩具，依貓咪個性產生 3D 追逐、撲倒或傲嬌半途放下等演出結果。"""
		dir_key = direction if direction in FETCH_DIRECTIONS else "center"
		dir_label, target_pos = FETCH_DIRECTIONS[dir_key]
		toy_name, throw_cue = FETCH_TOYS.get(self.toy_id, FETCH_TOYS["paper_ball"])

		self.throws += 1
		start_pos = (0.0, 0.3)

		# 依貓咪個性加權決定這次撿球的戲碼：傲嬌容易半途放下、貪吃會討賞、好動撲太猛會腳滑
		tsundere_drop_w = 18 + max(0, self.tsundere - 50) * 0.7
		treat_hint_w = 12 + max(0, self.gluttony - 55) * 0.8
		clumsy_w = 14 + max(0, self.playful - 55) * 0.4 + max(0, 50 - self.boldness) * 0.25
		clean_w = 45 + max(0, self.playful - 50) * 0.35

		outcomes = ["clean_return", "tsundere_drop", "clumsy_pounce", "treat_hint"]
		weights = [clean_w, tsundere_drop_w, clumsy_w, treat_hint_w]
		outcome = self.rng.choices(outcomes, weights=weights, k=1)[0]

		if outcome == "tsundere_drop":
			# 叼到半路放下，讓玩家聽出牠刻意停在半途等你叫牠的可愛傲嬌感
			mid_pos = (round(target_pos[0] * 0.45, 2), round(target_pos[1] * 0.55, 2))
			self.streak = 0
			narration = _(
				"你把{toy}往{dir}丟出去！{name}衝過去叼起來，卻在半路放下回頭瞄你，好像要你誇牠才肯拿過來。"
			).format(toy=toy_name, dir=dir_label, name=self.cat_name)
			return {
				"outcome": outcome,
				"direction": dir_key,
				"toy_id": self.toy_id,
				"toy_name": toy_name,
				"throw_start_pos": start_pos,
				"throw_end_pos": target_pos,
				"return_end_pos": mid_pos,
				"throw_cue": throw_cue,
				"chase_cue": "paw_dash",
				"return_cue": "meow_lazy",
				"followup_cue": "tail_thump",
				"brought_back": False,
				"streak": self.streak,
				"best_streak": self.best_streak,
				"narration": narration,
			}

		self.catches += 1
		self.streak += 1
		self.best_streak = max(self.best_streak, self.streak)

		if outcome == "clumsy_pounce":
			narration = _(
				"你把{toy}丟向{dir}！{name}飛撲過去時腳滑撞到紙箱，立刻甩甩頭裝沒事把{toy}叼回你手邊！（連接 {streak} 次）"
			).format(toy=toy_name, dir=dir_label, name=self.cat_name, streak=self.streak)
			return {
				"outcome": outcome,
				"direction": dir_key,
				"toy_id": self.toy_id,
				"toy_name": toy_name,
				"throw_start_pos": start_pos,
				"throw_end_pos": target_pos,
				"return_end_pos": start_pos,
				"throw_cue": throw_cue,
				"chase_cue": "clumsy_slip",
				"return_cue": "paw_steps",
				"followup_cue": "trill_greet",
				"brought_back": True,
				"streak": self.streak,
				"best_streak": self.best_streak,
				"narration": narration,
			}

		if outcome == "treat_hint":
			narration = _(
				"你把{toy}丟向{dir}！{name}一秒神速叼回你面前放下，用肉球拍拍你手背眼神示意：該賞小零食了吧？（連接 {streak} 次）"
			).format(toy=toy_name, dir=dir_label, name=self.cat_name, streak=self.streak)
			return {
				"outcome": outcome,
				"direction": dir_key,
				"toy_id": self.toy_id,
				"toy_name": toy_name,
				"throw_start_pos": start_pos,
				"throw_end_pos": target_pos,
				"return_end_pos": start_pos,
				"throw_cue": throw_cue,
				"chase_cue": "paw_dash",
				"return_cue": "gift_drop",
				"followup_cue": "meow_happy",
				"brought_back": True,
				"streak": self.streak,
				"best_streak": self.best_streak,
				"narration": narration,
			}

		narration = _(
			"咻！你把{toy}往{dir}丟出去，{name}像小火箭一樣衝刺撲住，得意「布嚕」一聲叼回你手上！（連接 {streak} 次）"
		).format(toy=toy_name, dir=dir_label, name=self.cat_name, streak=self.streak)
		return {
			"outcome": outcome,
			"direction": dir_key,
			"toy_id": self.toy_id,
			"toy_name": toy_name,
			"throw_start_pos": start_pos,
			"throw_end_pos": target_pos,
			"return_end_pos": start_pos,
			"throw_cue": throw_cue,
			"chase_cue": "paw_dash",
			"return_cue": "paw_steps",
			"followup_cue": "trill_greet",
			"brought_back": True,
			"streak": self.streak,
			"best_streak": self.best_streak,
			"narration": narration,
		}

	def get_summary(self) -> str:
		"""結束這場你丟我撿時，產生好聽的白話戰績總結。"""
		if self.throws == 0:
			return _("這次沒有丟出玩具，{name}歪著頭把{toy}又推近了一點。").format(
				name=self.cat_name,
				toy=self.current_toy_name,
			)
		return _("你丟我撿結束！共丟了 {throws} 次、{name}叼回 {catches} 次，最高連續叼回 {best} 次。").format(
			throws=self.throws,
			name=self.cat_name,
			catches=self.catches,
			best=self.best_streak,
		)
