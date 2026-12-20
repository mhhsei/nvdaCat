"""抱進懷裡跟節奏順毛放鬆模組：聽著貓咪的呼嚕呼吸節奏，慢慢把牠哄到睡著。

玩法輕鬆零壓力：
1. 把貓咪抱到胸口位置（貼耳溫暖立體聲），大約每 1.8 秒會有一次溫暖呼嚕聲。
2. 聽到呼嚕起伏後輕按一下空白鍵（不用急，1.4 秒內都算順對節奏）。
3. 順對 5 下後，貓咪就會發出一聲小小奶音，安心睡著在你懷裡！
"""

from __future__ import annotations

import time
from typing import Callable, Dict, Optional

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


class CuddleRhythmSession:
	"""管理抱進懷裡跟呼嚕呼吸節奏順毛的互動狀態。"""

	PULSE_INTERVAL_SEC = 1.8
	SYNC_WINDOW_SEC = 1.4
	TARGET_SYNCS = 5

	def __init__(
		self,
		cat_name: str,
		voice_pitch: float = 1.0,
		clock: Optional[Callable[[], float]] = None,
	):
		self.cat_name = cat_name
		self.voice_pitch = voice_pitch
		self.clock = clock or time.monotonic

		self.synced_count: int = 0
		self.asleep: bool = False
		now = self.clock()
		self._last_pulse_ts: float = now
		self._last_stroke_ts: float = -999.0
		self._pulse_count: int = 0

	def next_pulse(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""放出這一次的貼身呼嚕呼吸聲並記下節奏時間點。"""
		now = self.clock() if now_ts is None else now_ts
		self._last_pulse_ts = now
		self._pulse_count += 1
		cue = "nuzzle_purr" if self._pulse_count % 2 == 0 else "purr_soft"
		return {
			"cue": cue,
			"pos": (0.0, 0.2),
			"acoustic_env": "intimate",
		}

	def stroke(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""玩家按空白鍵順毛一下，檢查有沒有跟上貓咪呼嚕的呼吸節奏。"""
		if self.asleep:
			return {
				"outcome": "already_asleep",
				"cue": "purr_soft",
				"pos": (0.0, 0.2),
				"narration": _("{name}已經在你懷裡睡香香了喔。").format(name=self.cat_name),
			}

		now = self.clock() if now_ts is None else now_ts
		if (now - self._last_stroke_ts) < 0.35:
			return {
				"outcome": "too_fast",
				"cue": None,
				"pos": (0.0, 0.2),
				"narration": _("慢慢順著呼嚕節奏摸就好喔～"),
			}

		self._last_stroke_ts = now
		since_pulse = now - self._last_pulse_ts
		if 0.0 <= since_pulse <= self.SYNC_WINDOW_SEC:
			self.synced_count += 1
			if self.synced_count >= self.TARGET_SYNCS:
				self.asleep = True
				return {
					"outcome": "lullaby_asleep",
					"cue": "meow_lazy",
					"followup_cue": "purr_soft",
					"pos": (0.0, 0.2),
					"narration": _("好溫暖喔⋯⋯{name}呼出一聲小小奶音，安心睡著在你懷裡了！").format(
						name=self.cat_name,
					),
				}
			left = self.TARGET_SYNCS - self.synced_count
			return {
				"outcome": "synced_stroke",
				"cue": "nuzzle_purr",
				"pos": (0.0, 0.2),
				"narration": _("節奏剛剛好！{name}瞇起眼睛貼緊你，再順{left}下就睡著囉。").format(
					name=self.cat_name,
					left=left,
				),
			}

		return {
			"outcome": "gentle_stroke",
			"cue": "purr_soft",
			"pos": (0.0, 0.2),
			"narration": _("等下一次呼嚕聲出現再輕輕按空白鍵喔。"),
		}

	def get_summary(self) -> str:
		"""回傳結束懷裡順毛時的溫馨結語。"""
		if self.asleep:
			return _("你把{name}輕輕放回書桌暖枕頭上，牠睡得超熟。").format(name=self.cat_name)
		return _("暫時把{name}放下來，牠滿足地舔了舔你的手背。").format(name=self.cat_name)
