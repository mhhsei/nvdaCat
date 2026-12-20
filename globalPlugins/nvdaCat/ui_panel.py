"""NVDA 桌面電子貓單一互動面板、3D 逗貓棒遊戲、主房間佈置與 NVDA 設定面板。

所有視窗與設定面板都遵守無障礙設計與高效率原則：
1. CatInteractionDialog：單一平坦清單，按上下鍵瀏覽、Enter 執行、左右鍵切頁、商店頁按 1～5 跳分類、Esc 關閉。
2. WandGameDialog：3D 聽音辨位逗貓棒小遊戲，只用左右上方向鍵甩棒、空白鍵拉開、Enter 拔河、M 切模式。
3. RoomDecorDialog：自由擺放已從商店購得的聲學裝飾到已擴建的主房間方位格點。
4. CatSettingsPanel：原生整合進 NVDA 設定視窗，直接調音量、避讓、存在感、天氣、暴衝開關與自訂 .wav 音效包。
"""

from __future__ import annotations

import os
from typing import Callable, Dict, List, Optional, Tuple

from .audio_engine import get_available_output_devices, get_recommended_wav_cues
from .cat_profile import (
	AMBIENT_NARRATION_LABELS,
	AMBIENT_NARRATION_MODES,
	COMPANION_PRESETS,
	COMPANION_PRESET_CONFIGS,
	COMPANION_PRESET_LABELS,
	DOOR_MODES,
	DOOR_MODE_LABELS,
	PRESENCE_LABELS,
	PRESENCE_LEVELS,
	WEATHER_LABELS,
	WEATHER_MODES,
)
from .cuddle_game import CuddleRhythmSession
from .fetch_game import FETCH_DIRECTIONS, FETCH_TOYS
from .hide_seek import HideAndSeekSession
from .interactions import CatController
from .shop_service import find_shop_category_index
from .visual_catalog import (
	OVERLAY_SIZES,
	OVERLAY_SIZE_LABELS,
	OVERLAY_THEMES,
	OVERLAY_THEME_LABELS,
)
from .wand_game import WandGameSession

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text

try:
	import wx
	_WX_AVAILABLE = True
except ImportError:
	_WX_AVAILABLE = False

try:
	from gui import guiHelper
	from gui.settingsDialogs import SettingsPanel
	_NVDA_SETTINGS_AVAILABLE = True
except Exception:
	_NVDA_SETTINGS_AVAILABLE = False


# 由 GlobalPlugin 啟動與結束時登錄目前運作中的電子貓控制器，讓設定面板能即時套用修改
_ACTIVE_CONTROLLER: Optional[CatController] = None


def register_settings_controller(controller: Optional[CatController]) -> None:
	"""登錄或清除目前給 NVDA 設定面板使用的電子貓控制器。"""
	global _ACTIVE_CONTROLLER
	_ACTIVE_CONTROLLER = controller


if _WX_AVAILABLE:

	class WandGameDialog(wx.Dialog):
		"""3D 空間逗貓棒聽覺小遊戲視窗。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("3D 逗貓棒小遊戲 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._session: WandGameSession = controller.create_wand_session()
			self._finished = False

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			guide = _(
				"左、上、右方向鍵：甩向不同方位｜空白鍵：撲過來時拉開閃避｜"
				"Enter：讓牠咬住拔河｜M：切換舒壓／計分模式｜Esc：結束遊戲"
			)
			self.guide_label = wx.StaticText(panel, label=guide)
			self.status_label = wx.StaticText(
				panel,
				label=_("目前模式：{mode}｜分數：0").format(mode=self._session.get_mode_label()),
			)
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("結束並收起逗貓棒 (Esc)"))

			sizer.Add(self.guide_label, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.status_label, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=10)
			sizer.Add(self.btn_close, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.SetEscapeId(wx.ID_CANCEL)

			# 用極輕量的 250ms 視窗定時器只在遊戲打開時檢查撲擊倒數，關閉立刻停掉
			self._poll_timer = wx.Timer(self)
			self.Bind(wx.EVT_TIMER, self._on_timer, self._poll_timer)
			self._poll_timer.Start(250)

			self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
			self.btn_close.Bind(wx.EVT_BUTTON, self._on_close)
			self.Bind(wx.EVT_CLOSE, self._on_close)
			panel.SetFocus()

		def _announce_game(self, result: dict) -> None:
			"""播放逗貓棒與貓咪追逐的 3D 移動音效，並報讀短提示。"""
			pitch = self._controller.profile.effective_voice_pitch
			pos = result.get("pos", (0.0, 0.9))
			start_pos = result.get("start_pos")
			wand_cue = result.get("wand_cue")
			if isinstance(wand_cue, str):
				self._controller.audio.play(wand_cue, position=pos, urgent=True)  # type: ignore[arg-type]
			cat_cue = result.get("cat_cue")
			if isinstance(cat_cue, str):
				if start_pos is not None and start_pos != pos:
					self._controller.audio.play_moving(cat_cue, start_pos, pos, voice_pitch=pitch)  # type: ignore[arg-type]
				else:
					self._controller.audio.play(cat_cue, position=pos, voice_pitch=pitch)  # type: ignore[arg-type]

			self.status_label.SetLabel(
				_("目前模式：{mode}｜分數：{score}").format(
					mode=self._session.get_mode_label(),
					score=self._session.score,
				)
			)
			msg = result.get("narration")
			if isinstance(msg, str) and msg:
				self._controller._speak(msg, force=True, urgent=True)

		def _on_timer(self, event: wx.TimerEvent) -> None:
			"""定時檢查計分模式下玩家有沒有來不及拉開逗貓棒。"""
			timeout_res = self._session.poll_timeout()
			if timeout_res is not None:
				self._announce_game(timeout_res)

		def _on_key(self, event: wx.KeyEvent) -> None:
			"""處理逗貓棒操作按鍵。"""
			code = event.GetKeyCode()
			if code == wx.WXK_LEFT:
				self._announce_game(self._session.swish("left"))
			elif code == wx.WXK_UP:
				self._announce_game(self._session.swish("center"))
			elif code == wx.WXK_RIGHT:
				self._announce_game(self._session.swish("right"))
			elif code == wx.WXK_SPACE:
				self._announce_game(self._session.pull_away())
			elif code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
				self._announce_game(self._session.let_catch())
			elif code in (ord("M"), ord("m")):
				self._session.toggle_mode()
				self._controller._speak(
					_("已切換為：{mode}。").format(mode=self._session.get_mode_label()),
					force=True,
				)
			elif code == wx.WXK_ESCAPE:
				self._finish_and_close()
			else:
				event.Skip()

		def _on_close(self, event: wx.Event) -> None:
			self._finish_and_close()

		def _finish_and_close(self) -> None:
			"""停止計時器並安全結算逗貓棒小遊戲，防止雙重關閉引發崩潰。"""
			if self._finished:
				return
			self._finished = True
			self._poll_timer.Stop()
			self._controller.finish_wand_session(self._session)
			self.EndModal(wx.ID_CANCEL)

	class TrickTrainingDialog(wx.Dialog):
		"""才藝訓練與表演視窗：上下鍵選招式，按 Enter 訓練或請貓咪當場表演。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("教牠學才藝 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._trick_ids: List[str] = []

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			tip = wx.StaticText(panel, label=_("選擇一項才藝按 Enter 練習，練到 100% 就會表演討誇獎："))
			self.trick_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(460, 220))
			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_do = wx.Button(panel, label=_("訓練／表演 (Enter)"))
			self.btn_do.SetDefault()
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("返回面板 (Esc)"))
			btn_row.Add(self.btn_do, flag=wx.RIGHT, border=8)
			btn_row.Add(self.btn_close)

			sizer.Add(tip, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.trick_list, proportion=1, flag=wx.LEFT | wx.RIGHT | wx.EXPAND, border=10)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			self.SetEscapeId(wx.ID_CANCEL)

			self.trick_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_train)
			self.btn_do.Bind(wx.EVT_BUTTON, self._on_train)
			self.btn_close.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CANCEL))

			self._refresh(keep_idx=False)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.trick_list.SetFocus()

		def _refresh(self, keep_idx: bool = True) -> None:
			prev = self.trick_list.GetSelection() if keep_idx else 0
			entries = self._controller.get_trick_menu_items()
			self._trick_ids = [tid for tid, _lbl in entries]
			self.trick_list.Set([lbl for _tid, lbl in entries])
			if entries:
				self.trick_list.SetSelection(max(0, min(prev, len(entries) - 1)))

		def _on_train(self, event: wx.Event) -> None:
			idx = self.trick_list.GetSelection()
			if idx == wx.NOT_FOUND or idx >= len(self._trick_ids):
				return
			self._controller.train_or_perform_trick(self._trick_ids[idx])
			self._refresh(keep_idx=True)
			self.trick_list.SetFocus()

	class PetCatDialog(wx.Dialog):
		"""摸貓貓單一入口視窗：上下鍵選撫摸方式，Enter 連續撫摸，依序下巴、背上、頭頂可達成完美順毛。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("摸貓貓 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._action_ids: List[str] = []

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			tip = wx.StaticText(panel, label=controller.get_pet_hint())
			self.pet_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(460, 200))
			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_do = wx.Button(panel, label=_("摸摸看 (Enter)"))
			self.btn_do.SetDefault()
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("返回面板 (Esc)"))
			btn_row.Add(self.btn_do, flag=wx.RIGHT, border=8)
			btn_row.Add(self.btn_close)

			sizer.Add(tip, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.pet_list, proportion=1, flag=wx.LEFT | wx.RIGHT | wx.EXPAND, border=10)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			self.SetEscapeId(wx.ID_CANCEL)

			self.pet_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_pet)
			self.btn_do.Bind(wx.EVT_BUTTON, self._on_pet)
			self.btn_close.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CANCEL))

			self._refresh(keep_idx=False)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.pet_list.SetFocus()

		def _refresh(self, keep_idx: bool = True) -> None:
			"""重新取得撫摸選項（肚子選項的文字會隨貓薄荷與免費特權變動）並保留原本選取位置。"""
			prev = self.pet_list.GetSelection() if keep_idx else 0
			entries = self._controller.get_pet_menu_items()
			self._action_ids = [aid for aid, _lbl in entries]
			self.pet_list.Set([lbl for _aid, lbl in entries])
			if entries:
				self.pet_list.SetSelection(max(0, min(prev, len(entries) - 1)))

		def _on_pet(self, event: wx.Event) -> None:
			idx = self.pet_list.GetSelection()
			if idx == wx.NOT_FOUND or idx >= len(self._action_ids):
				return
			self._controller.execute_pet_action(self._action_ids[idx])
			self._refresh(keep_idx=True)
			self.pet_list.SetFocus()

	class HideSeekDialog(wx.Dialog):
		"""3D 聽音躲貓貓視窗：戴上耳機聽出空間悶音與殘響來自哪個角落。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("3D 聽音躲貓貓 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._session: HideAndSeekSession = controller.create_hide_seek_session()
			self._spot_ids: List[str] = []

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			self.tip = wx.StaticText(
				panel,
				label=_("用耳機聽貓咪聲音來自哪個方向，上下鍵選地點按 Enter 抓牠（按 R 再聽一次線索）："),
			)
			self.spot_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(420, 180))
			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_guess = wx.Button(panel, label=_("就是這裡！抓牠 (Enter)"))
			self.btn_guess.SetDefault()
			self.btn_replay = wx.Button(panel, label=_("再聽一次線索 (&R)"))
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("先不找了 (Esc)"))
			btn_row.Add(self.btn_guess, flag=wx.RIGHT, border=8)
			btn_row.Add(self.btn_replay, flag=wx.RIGHT, border=8)
			btn_row.Add(self.btn_close)

			sizer.Add(self.tip, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.spot_list, proportion=1, flag=wx.LEFT | wx.RIGHT | wx.EXPAND, border=10)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			self.SetEscapeId(wx.ID_CANCEL)

			choices = self._session.get_spot_choices()
			self._spot_ids = [sid for sid, _lbl in choices]
			self.spot_list.Set([lbl for _sid, lbl in choices])
			if choices:
				self.spot_list.SetSelection(0)

			self.spot_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_guess)
			self.spot_list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
			self.btn_guess.Bind(wx.EVT_BUTTON, self._on_guess)
			self.btn_replay.Bind(wx.EVT_BUTTON, self._on_replay)
			self.btn_close.Bind(wx.EVT_BUTTON, self._on_close)
			self.Bind(wx.EVT_CLOSE, self._on_close)

			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.spot_list.SetFocus()
			wx.CallAfter(self._play_clue, announce=True)

		def _play_clue(self, announce: bool = True) -> None:
			clue = self._session.get_clue()
			self._controller.audio.play(
				str(clue["cue"]),
				position=clue["pos"],  # type: ignore[arg-type]
				voice_pitch=self._controller.profile.effective_voice_pitch,
				urgent=True,
				acoustic_env=str(clue["acoustic_env"]),
			)
			if announce:
				self._controller._speak(str(clue["narration"]), force=True)

		def _on_list_key(self, event: wx.KeyEvent) -> None:
			if event.GetKeyCode() in (ord("R"), ord("r")):
				self._play_clue(announce=False)
				return
			event.Skip()

		def _on_replay(self, event: wx.Event) -> None:
			self._play_clue(announce=False)
			self.spot_list.SetFocus()

		def _on_guess(self, event: wx.Event) -> None:
			idx = self.spot_list.GetSelection()
			if idx == wx.NOT_FOUND or idx >= len(self._spot_ids):
				return
			res = self._session.guess_spot(self._spot_ids[idx])
			self._controller._play_outcome_audio(res, urgent=True)
			self._controller._speak(str(res.get("narration") or ""), force=True, urgent=True)
			if self._session.finished:
				self._controller.finish_hide_seek_session(self._session)
				self.EndModal(wx.ID_OK)
				return
			self.spot_list.SetFocus()

		def _on_close(self, event: wx.Event) -> None:
			self._controller.finish_hide_seek_session(self._session)
			self.EndModal(wx.ID_CANCEL)

	class CuddlePurrDialog(wx.Dialog):
		"""抱進懷裡跟呼嚕節奏順毛視窗：聽貼身呼吸節奏按空白鍵哄睡。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("抱進懷裡呼嚕哄睡 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._session: CuddleRhythmSession = controller.create_cuddle_session()
			self._finished = False

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			self.guide_label = wx.StaticText(
				panel,
				label=_(
					"戴上耳機聽{name}在胸口的呼嚕聲，每次呼嚕起伏後輕按一下空白鍵順毛；"
					"順對 5 下就會在你懷裡睡著（Esc 放下來）。"
				).format(name=controller.profile.name),
			)
			self.status_label = wx.StaticText(
				panel,
				label=_("已跟上節奏：0 / {total}").format(total=CuddleRhythmSession.TARGET_SYNCS),
			)
			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_stroke = wx.Button(panel, label=_("輕輕順毛 (Space)"))
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("輕輕放下來 (Esc)"))
			btn_row.Add(self.btn_stroke, flag=wx.RIGHT, border=8)
			btn_row.Add(self.btn_close)

			sizer.Add(self.guide_label, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.status_label, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=10)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.SetEscapeId(wx.ID_CANCEL)

			# 只在抱進懷裡視窗開啟期間用計時器送出約每 1.8 秒一次的呼吸呼嚕節拍，關閉立刻停掉
			self._pulse_timer = wx.Timer(self)
			self.Bind(wx.EVT_TIMER, self._on_pulse_timer, self._pulse_timer)
			self._pulse_timer.Start(int(CuddleRhythmSession.PULSE_INTERVAL_SEC * 1000))

			self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
			self.btn_stroke.Bind(wx.EVT_BUTTON, self._on_stroke_btn)
			self.btn_close.Bind(wx.EVT_BUTTON, self._on_close)
			self.Bind(wx.EVT_CLOSE, self._on_close)
			panel.SetFocus()
			wx.CallAfter(self._start_cuddle)

		def _start_cuddle(self) -> None:
			"""視窗開啟後立刻送出第一次胸口呼嚕與引導提示。"""
			self._emit_pulse()
			self._controller._speak(
				_("把{name}抱進懷裡了，聽到呼嚕聲就按空白鍵順毛。").format(
					name=self._controller.profile.name,
				),
				force=True,
			)

		def _emit_pulse(self) -> None:
			"""播放一次貼近胸口的呼嚕呼吸聲。"""
			if self._finished or self._session.asleep:
				return
			pulse = self._session.next_pulse()
			self._controller.audio.play(
				str(pulse["cue"]),
				position=pulse["pos"],  # type: ignore[arg-type]
				voice_pitch=self._controller.profile.effective_voice_pitch,
				urgent=True,
				acoustic_env=str(pulse["acoustic_env"]),
			)

		def _on_pulse_timer(self, event: wx.TimerEvent) -> None:
			self._emit_pulse()

		def _do_stroke(self) -> None:
			"""執行一次順毛並更新目前進度與睡著狀態。"""
			if self._finished:
				return
			res = self._session.stroke()
			pitch = self._controller.profile.effective_voice_pitch
			pos = res.get("pos", (0.0, 0.2))
			cue = res.get("cue")
			if isinstance(cue, str):
				self._controller.audio.play(
					cue,
					position=pos,  # type: ignore[arg-type]
					voice_pitch=pitch,
					urgent=True,
					acoustic_env="intimate",
				)
			followup = res.get("followup_cue")
			if isinstance(followup, str):
				self._controller.audio.play(
					followup,
					position=pos,  # type: ignore[arg-type]
					voice_pitch=pitch,
					acoustic_env="intimate",
				)

			self.status_label.SetLabel(
				_("已跟上節奏：{done} / {total}").format(
					done=self._session.synced_count,
					total=CuddleRhythmSession.TARGET_SYNCS,
				)
			)
			msg = res.get("narration")
			if isinstance(msg, str) and msg:
				self._controller._speak(msg, force=True, urgent=True)
			if self._session.asleep:
				self._finish_and_close(wx.ID_OK)

		def _on_stroke_btn(self, event: wx.Event) -> None:
			self._do_stroke()

		def _on_key(self, event: wx.KeyEvent) -> None:
			code = event.GetKeyCode()
			if code == wx.WXK_SPACE:
				self._do_stroke()
				return
			if code == wx.WXK_ESCAPE:
				self._finish_and_close(wx.ID_CANCEL)
				return
			event.Skip()

		def _finish_and_close(self, modal_code: int) -> None:
			"""停止呼嚕計時器並結算這次懷裡哄睡體驗。"""
			if self._finished:
				return
			self._finished = True
			self._pulse_timer.Stop()
			self._controller.finish_cuddle_session(self._session)
			self.EndModal(modal_code)

		def _on_close(self, event: wx.Event) -> None:
			self._finish_and_close(wx.ID_CANCEL)

	class FetchGameDialog(wx.Dialog):
		"""3D 你丟我撿無障礙小遊戲視窗：用左右上方向鍵往房間不同角落丟出玩具給貓咪追。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("3D 你丟我撿 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE,
			)
			self._controller = controller
			self._session = controller.create_fetch_session()
			self._finished = False

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			self.guide_label = wx.StaticText(
				panel,
				label=_("按左／上／右方向鍵往房間各角落丟出玩具，按 T 切換玩具，按 Esc 結束。"),
			)
			self.status_label = wx.StaticText(
				panel,
				label=_("目前玩具：{toy}｜連擊：0").format(toy=self._session.current_toy_name),
			)
			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_left = wx.Button(panel, label=_("往左丟 (左鍵)"))
			self.btn_center = wx.Button(panel, label=_("往前丟 (上鍵)"))
			self.btn_right = wx.Button(panel, label=_("往右丟 (右鍵)"))
			self.btn_toy = wx.Button(panel, label=_("換玩具 (T)"))
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("結束收工"))
			for btn in (self.btn_left, self.btn_center, self.btn_right, self.btn_toy, self.btn_close):
				btn_row.Add(btn, flag=wx.RIGHT, border=6)

			sizer.Add(self.guide_label, flag=wx.ALL | wx.EXPAND, border=10)
			sizer.Add(self.status_label, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=10)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)
			panel.SetSizer(sizer)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.SetEscapeId(wx.ID_CANCEL)

			self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
			self.btn_left.Bind(wx.EVT_BUTTON, lambda evt: self._throw("left"))
			self.btn_center.Bind(wx.EVT_BUTTON, lambda evt: self._throw("center"))
			self.btn_right.Bind(wx.EVT_BUTTON, lambda evt: self._throw("right"))
			self.btn_toy.Bind(wx.EVT_BUTTON, self._on_cycle_toy)
			self.btn_close.Bind(wx.EVT_BUTTON, self._on_close)
			self.Bind(wx.EVT_CLOSE, self._on_close)
			panel.SetFocus()

		def _throw(self, direction: str) -> None:
			"""執行一次 3D 投擲並依序播放玩具飛出、貓咪撲接與叼回的空間軌跡音效。"""
			res = self._session.throw(direction)
			pitch = self._controller.profile.effective_voice_pitch
			start_pos = res["throw_start_pos"]
			end_pos = res["throw_end_pos"]
			ret_pos = res["return_end_pos"]

			self._controller.audio.play_moving(
				str(res["throw_cue"]),
				start_pos,  # type: ignore[arg-type]
				end_pos,  # type: ignore[arg-type]
				voice_pitch=1.0,
				urgent=True,
			)
			self._controller.audio.play_moving(
				str(res["chase_cue"]),
				start_pos,  # type: ignore[arg-type]
				end_pos,  # type: ignore[arg-type]
				voice_pitch=pitch,
			)
			self._controller.audio.play_moving(
				str(res["return_cue"]),
				end_pos,  # type: ignore[arg-type]
				ret_pos,  # type: ignore[arg-type]
				voice_pitch=pitch,
			)
			followup = res.get("followup_cue")
			if isinstance(followup, str):
				self._controller.audio.play(
					followup,
					position=ret_pos,  # type: ignore[arg-type]
					voice_pitch=pitch,
				)

			self.status_label.SetLabel(
				_("目前玩具：{toy}｜共丟 {throws} 次｜連擊：{streak}").format(
					toy=res["toy_name"],
					throws=self._session.throws,
					streak=res["streak"],
				)
			)
			self._controller._speak(str(res.get("narration") or ""), force=True, urgent=True)

		def _on_cycle_toy(self, event: Optional[wx.Event] = None) -> None:
			"""輪流切換紙團、鈴鐺球與羽毛小老鼠。"""
			_tid, toy_name = self._session.cycle_toy()
			self.status_label.SetLabel(
				_("目前玩具：{toy}｜共丟 {throws} 次｜連擊：{streak}").format(
					toy=toy_name,
					throws=self._session.throws,
					streak=self._session.streak,
				)
			)
			self._controller._speak(_("換成「{toy}」準備丟出去。").format(toy=toy_name), force=True)

		def _on_key(self, event: wx.KeyEvent) -> None:
			code = event.GetKeyCode()
			if code == wx.WXK_LEFT:
				self._throw("left")
				return
			if code == wx.WXK_UP:
				self._throw("center")
				return
			if code == wx.WXK_RIGHT:
				self._throw("right")
				return
			if code in (ord("T"), ord("t")):
				self._on_cycle_toy()
				return
			if code == wx.WXK_ESCAPE:
				self._finish_and_close(wx.ID_CANCEL)
				return
			event.Skip()

		def _finish_and_close(self, modal_code: int) -> None:
			if self._finished:
				return
			self._finished = True
			self._controller.finish_fetch_session(self._session)
			self.EndModal(modal_code)

		def _on_close(self, event: wx.Event) -> None:
			self._finish_and_close(wx.ID_CANCEL)

	class RoomDecorDialog(wx.Dialog):
		"""佈置桌面主房間的無障礙視窗：挑選已解鎖的方位格點，自由擺放或撤下已擁有的聲學裝飾。"""

		def __init__(self, parent: Optional[wx.Window], controller: CatController) -> None:
			super().__init__(
				parent,
				title=_("佈置主房間 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
			)
			self._controller = controller
			self._slot_ids: List[str] = []
			self._decor_ids: List[str] = []

			panel = wx.Panel(self)
			sizer = wx.BoxSizer(wx.VERTICAL)
			sizer.Add(
				wx.StaticText(panel, label=_("先選一個已擴建解鎖的方位格點，再選已擁有的裝飾物件（按「擺放到此格點」立刻試聽）：")),
				flag=wx.ALL | wx.EXPAND,
				border=8,
			)

			self.slot_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(460, 140))
			self.decor_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(460, 180))
			sizer.Add(self.slot_list, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=8)
			sizer.Add(self.decor_list, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=8)

			btn_row = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_place = wx.Button(panel, label=_("擺放到此格點 (&P)"))
			self.btn_place.SetDefault()
			self.btn_clear = wx.Button(panel, label=_("清空此格點 (&R)"))
			self.btn_scan = wx.Button(panel, label=_("3D 掃描房間 (&S)"))
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("關閉 (&C)"))
			for btn in (self.btn_place, self.btn_clear, self.btn_scan, self.btn_close):
				btn_row.Add(btn, flag=wx.RIGHT, border=6)
			sizer.Add(btn_row, flag=wx.ALL | wx.ALIGN_RIGHT, border=8)

			panel.SetSizer(sizer)
			self.SetEscapeId(wx.ID_CANCEL)
			self.btn_place.Bind(wx.EVT_BUTTON, self._on_place)
			self.btn_clear.Bind(wx.EVT_BUTTON, self._on_clear)
			self.btn_scan.Bind(wx.EVT_BUTTON, self._on_scan)
			self.btn_close.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CANCEL))
			self.decor_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_place)

			self._refresh(keep_selection=False)
			sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.slot_list.SetFocus()

		def _refresh(self, keep_selection: bool = True) -> None:
			"""更新格點擺設狀態與裝飾解鎖清單。"""
			prev_s = self.slot_list.GetSelection() if keep_selection else 0
			prev_d = self.decor_list.GetSelection() if keep_selection else 0
			data = self._controller.get_decor_menu_data()
			slots = data["slots"]  # type: ignore[assignment]
			decors = data["decors"]  # type: ignore[assignment]

			self._slot_ids = [sid for sid, _lbl, _cur in slots]
			self.slot_list.Set([f"{lbl}（目前：{cur}）" for _sid, lbl, cur in slots])

			self._decor_ids = [did for did, _name, _desc, _un in decors]
			decor_labels = []
			for _did, name, desc, unlocked in decors:
				tag = _("已擁有") if unlocked else _("商店購買")
				decor_labels.append(f"{name} [{tag}] — {desc}")
			self.decor_list.Set(decor_labels)

			if self._slot_ids:
				self.slot_list.SetSelection(max(0, min(prev_s, len(self._slot_ids) - 1)))
			if self._decor_ids:
				self.decor_list.SetSelection(max(0, min(prev_d, len(self._decor_ids) - 1)))

		def _on_place(self, event: wx.Event) -> None:
			s_idx = self.slot_list.GetSelection()
			d_idx = self.decor_list.GetSelection()
			if s_idx == wx.NOT_FOUND or d_idx == wx.NOT_FOUND:
				return
			self._controller.place_room_decor(self._slot_ids[s_idx], self._decor_ids[d_idx])
			self._refresh(keep_selection=True)

		def _on_clear(self, event: wx.Event) -> None:
			s_idx = self.slot_list.GetSelection()
			if s_idx == wx.NOT_FOUND:
				return
			self._controller.place_room_decor(self._slot_ids[s_idx], "")
			self._refresh(keep_selection=True)

		def _on_scan(self, event: wx.Event) -> None:
			self._controller.scan_main_room()

	class CatInteractionDialog(wx.Dialog):
		"""用「日常逗貓／房間商店／生活與設定」三分頁與急事置頂，徹底防迷路的無障礙互動視窗。"""

		TAB_ORDER: Tuple[str, ...] = ("daily", "shop", "life")

		def __init__(
			self,
			parent: Optional[wx.Window],
			controller: CatController,
			on_closed: Optional[Callable[[], None]] = None,
		) -> None:
			super().__init__(
				parent,
				title=_("NVDA 電子貓 — {name}").format(name=controller.profile.name),
				style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
			)
			self._controller = controller
			self._on_closed = on_closed
			self._action_ids: List[str] = []
			self._action_items: List[Tuple[str, str]] = []
			self._current_tab: str = "daily"

			panel = wx.Panel(self)
			root_sizer = wx.BoxSizer(wx.VERTICAL)

			# 上方顯示即時狀態與左右鍵分頁提示
			self.summary_label = wx.StaticText(panel, label=controller.get_panel_summary())
			self.tab_label = wx.StaticText(panel, label="")
			root_sizer.Add(self.summary_label, flag=wx.ALL | wx.EXPAND, border=8)
			root_sizer.Add(self.tab_label, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=8)

			# 主體是一層精簡清單（約 9～10 項），按左右鍵切換兩大頁面
			self.action_list = wx.ListBox(panel, style=wx.LB_SINGLE, size=(460, 320))
			root_sizer.Add(self.action_list, proportion=1, flag=wx.LEFT | wx.RIGHT | wx.EXPAND, border=8)

			# 底部按鈕列：執行、切換分頁、關閉
			btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
			self.btn_execute = wx.Button(panel, label=_("執行 (&E)"))
			self.btn_execute.SetDefault()
			self.btn_tab = wx.Button(panel, label=_("切換分頁 (左右鍵)"))
			self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label=_("關閉 (&C)"))
			btn_sizer.Add(self.btn_execute, flag=wx.RIGHT, border=8)
			btn_sizer.Add(self.btn_tab, flag=wx.RIGHT, border=8)
			btn_sizer.Add(self.btn_close)
			root_sizer.Add(btn_sizer, flag=wx.ALL | wx.ALIGN_RIGHT, border=10)

			panel.SetSizer(root_sizer)
			self.SetEscapeId(wx.ID_CANCEL)

			self.action_list.Bind(wx.EVT_LISTBOX_DCLICK, self._on_execute)
			self.action_list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
			self.btn_execute.Bind(wx.EVT_BUTTON, self._on_execute)
			self.btn_tab.Bind(wx.EVT_BUTTON, self._on_toggle_tab)
			self.btn_close.Bind(wx.EVT_BUTTON, self._on_close)
			self.Bind(wx.EVT_CLOSE, self._on_close)

			self.refresh_actions(keep_selection=False)
			root_sizer.Fit(panel)
			self.Fit()
			self.CentreOnScreen()
			self.action_list.SetFocus()

		def _tab_title(self) -> str:
			if self._current_tab == "daily":
				return _("目前頁面：日常逗貓（第 1/3 頁，按左／右鍵切換「房間商店」或「生活與設定」）")
			if self._current_tab == "shop":
				return _("目前頁面：房間商店（第 2/3 頁，按 1～5 跳分類，左／右鍵切換分頁）")
			return _("目前頁面：生活與設定（第 3/3 頁，按左／右鍵切換「日常逗貓」或「房間商店」）")

		def _on_list_key(self, event: wx.KeyEvent) -> None:
			"""在清單上支援左右鍵切換三分頁，商店頁另支援數字鍵 1～5 快速跳到分類首項。"""
			key_code = event.GetKeyCode()
			if key_code == wx.WXK_LEFT:
				self._switch_tab(-1)
				return
			if key_code == wx.WXK_RIGHT:
				self._switch_tab(1)
				return
			if self._current_tab == "shop":
				digit = None
				if ord("1") <= key_code <= ord("5"):
					digit = key_code - ord("0")
				elif wx.WXK_NUMPAD1 <= key_code <= wx.WXK_NUMPAD5:
					digit = (key_code - wx.WXK_NUMPAD1) + 1
				if digit is not None:
					hit = find_shop_category_index(self._action_items, digit)
					if hit is None:
						self._controller._speak(_("這個商店分類目前沒有項目。"), force=True)
					else:
						target_idx, cat_name = hit
						self.action_list.SetSelection(target_idx)
						self._controller._speak(
							_("已跳到【{cat}】：{item}").format(
								cat=cat_name,
								item=self._action_items[target_idx][1],
							),
							force=True,
						)
					return
			event.Skip()

		def _on_toggle_tab(self, event: wx.Event) -> None:
			self._switch_tab(1)

		def _switch_tab(self, delta: int = 1) -> None:
			idx = self.TAB_ORDER.index(self._current_tab) if self._current_tab in self.TAB_ORDER else 0
			self._current_tab = self.TAB_ORDER[(idx + delta) % len(self.TAB_ORDER)]
			self.refresh_actions(keep_selection=False)
			self.action_list.SetFocus()
			tab_labels = {
				"daily": _("日常逗貓"),
				"shop": _("房間商店"),
				"life": _("生活與設定"),
			}
			tab_name = tab_labels.get(self._current_tab, _("日常逗貓"))
			if self._current_tab == "shop":
				coins = self._controller.economy.state.coins
				self._controller._speak(
					_("已切換到「{tab}」，目前有 {coins} 金幣，按數字鍵 1 到 5 可快速跳分類。").format(
						tab=tab_name,
						coins=coins,
					),
					force=True,
				)
			else:
				self._controller._speak(_("已切換到「{tab}」。").format(tab=tab_name), force=True)

		def refresh_actions(self, keep_selection: bool = True) -> None:
			"""更新清單文字與即時狀態，同時把游標留在玩家剛才選的那一列。"""
			prev_idx = self.action_list.GetSelection() if keep_selection else 0
			actions = self._controller.get_menu_actions(tab=self._current_tab)
			self._action_items = list(actions)
			self._action_ids = [action_id for action_id, _label in actions]
			labels = [label for _action_id, label in actions]

			self.SetTitle(_("NVDA 電子貓 — {name}").format(name=self._controller.profile.name))
			self.summary_label.SetLabel(self._controller.get_panel_summary())
			self.tab_label.SetLabel(self._tab_title())
			self.action_list.Set(labels)

			if labels:
				safe_idx = max(0, min(prev_idx, len(labels) - 1))
				self.action_list.SetSelection(safe_idx)

		def _run_modal_dialog(self, dlg_cls: type) -> None:
			"""統一開啟與銷毀子視窗，避免重複撰寫大量樣板。"""
			dlg = dlg_cls(self, self._controller)
			try:
				dlg.ShowModal()
			finally:
				dlg.Destroy()

		def _on_execute(self, event: wx.Event) -> None:
			"""執行目前選取的互動項目，並決定要不要開啟小遊戲、才藝、躲貓貓、改名或關閉。"""
			idx = self.action_list.GetSelection()
			if idx == wx.NOT_FOUND or idx >= len(self._action_ids):
				return
			action_id = self._action_ids[idx]
			result = self._controller.execute_menu_action(action_id)

			if result.get("needs_rename_prompt"):
				self._prompt_rename()
			elif result.get("needs_whisper_prompt"):
				self._prompt_whisper()
			elif result.get("needs_alarm_prompt"):
				self._prompt_alarm_time()
			else:
				dialog_map = {
					"needs_wand_dialog": WandGameDialog,
					"needs_fetch_dialog": FetchGameDialog,
					"needs_decor_dialog": RoomDecorDialog,
					"needs_tricks_dialog": TrickTrainingDialog,
					"needs_pet_dialog": PetCatDialog,
					"needs_hide_seek_dialog": HideSeekDialog,
					"needs_cuddle_dialog": CuddlePurrDialog,
				}
				for flag, dlg_cls in dialog_map.items():
					if result.get(flag):
						self._run_modal_dialog(dlg_cls)
						break

			if result.get("should_close"):
				self._close_panel()
				return

			self.refresh_actions(keep_selection=True)
			self.action_list.SetFocus()

		def _prompt_alarm_time(self) -> None:
			"""彈出鬧鐘時間輸入框，讓主人自由輸入 24 小時制起床時間（例如 07:30）。"""
			dlg = wx.TextEntryDialog(
				parent=self,
				message=_("請輸入起床時間（24 小時制，例如 07:30 或 8:15）："),
				caption=_("設定清晨踩臉鬧鐘"),
				value=self._controller.life.alarm.format_time(),
			)
			try:
				if dlg.ShowModal() == wx.ID_OK:
					from . import life_service
					life_service.set_wake_alarm_from_text(self._controller, dlg.GetValue())
			finally:
				dlg.Destroy()

		def _prompt_rename(self) -> None:
			"""彈出簡單的改名輸入框，讓主人隨時替貓咪換名字。"""
			dlg = wx.TextEntryDialog(
				parent=self,
				message=_("請輸入想幫貓咪換的新名字："),
				caption=_("幫貓咪改名字"),
				value=self._controller.profile.name,
			)
			try:
				if dlg.ShowModal() == wx.ID_OK:
					self._controller.rename_cat(dlg.GetValue())
			finally:
				dlg.Destroy()

		def _prompt_whisper(self) -> None:
			"""彈出軟萌情緒樹洞輸入框，讓主人純本地向貓咪傾訴心裡話。"""
			dlg = wx.TextEntryDialog(
				parent=self,
				message=_("想跟{name}說什麼悄悄話？（純本地陪伴，不會保存或上傳）").format(
					name=self._controller.profile.name,
				),
				caption=_("跟貓咪說悄悄話"),
				value="",
			)
			try:
				if dlg.ShowModal() == wx.ID_OK:
					self._controller.whisper_to_cat(dlg.GetValue())
			finally:
				dlg.Destroy()

		def _on_close(self, event: wx.Event) -> None:
			"""按 Esc 或關閉按鈕時安全關掉視窗並回到原本程式。"""
			self._close_panel()

		def _close_panel(self) -> None:
			"""釋放互動面板視窗資源並通知外掛主體清除參考。"""
			if self._on_closed is not None:
				callback = self._on_closed
				self._on_closed = None
				try:
					callback()
				except Exception:
					pass
			self.Destroy()


if _WX_AVAILABLE and _NVDA_SETTINGS_AVAILABLE:

	class CatSettingsPanel(SettingsPanel):
		"""整合進 NVDA 設定視窗的電子貓專屬設定頁。"""

		title = _("NVDA 電子貓")

		def makeSettings(self, settingsSizer: wx.Sizer) -> None:
			"""建立電子貓音量、語音避讓、存在感、天氣、開關與自訂音效包欄位。"""
			helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
			ctrl = _ACTIVE_CONTROLLER
			if ctrl is None:
				helper.addItem(wx.StaticText(self, label=_("電子貓外掛尚未就緒。")))
				return

			prefs = ctrl.profile.preferences
			self._preset_keys: List[str] = list(COMPANION_PRESETS) + ["custom"]
			preset_choices = [COMPANION_PRESET_LABELS[k] for k in self._preset_keys]
			self._preset_choice = helper.addLabeledControl(
				_("常駐場景:"),
				wx.Choice,
				choices=preset_choices,
			)
			preset_idx = self._preset_keys.index(prefs.companion_preset) if prefs.companion_preset in self._preset_keys else 1
			self._preset_choice.SetSelection(preset_idx)
			self._preset_choice.Bind(wx.EVT_CHOICE, self._on_preset_changed)

			self._volume_slider = helper.addLabeledControl(
				_("總音量:"),
				wx.Slider,
				value=int(round(prefs.master_volume * 100)),
				minValue=0,
				maxValue=100,
			)
			self._duck_slider = helper.addLabeledControl(
				_("說話時貓音量:"),
				wx.Slider,
				value=int(round(prefs.ducking_ratio * 100)),
				minValue=10,
				maxValue=100,
			)

			presence_choices = [PRESENCE_LABELS[k] for k in PRESENCE_LEVELS]
			self._presence_choice = helper.addLabeledControl(
				_("愛吵程度:"),
				wx.Choice,
				choices=presence_choices,
			)
			p_idx = PRESENCE_LEVELS.index(prefs.presence_level) if prefs.presence_level in PRESENCE_LEVELS else 1
			self._presence_choice.SetSelection(p_idx)

			weather_choices = [WEATHER_LABELS[k] for k in WEATHER_MODES]
			self._weather_choice = helper.addLabeledControl(
				_("天氣:"),
				wx.Choice,
				choices=weather_choices,
			)
			w_idx = WEATHER_MODES.index(prefs.weather_mode) if prefs.weather_mode in WEATHER_MODES else 0
			self._weather_choice.SetSelection(w_idx)

			amb_choices = [AMBIENT_NARRATION_LABELS[k] for k in AMBIENT_NARRATION_MODES]
			self._ambient_mode_choice = helper.addLabeledControl(
				_("背景怎麼演:"),
				wx.Choice,
				choices=amb_choices,
			)
			a_idx = (
				AMBIENT_NARRATION_MODES.index(prefs.ambient_narration_mode)
				if prefs.ambient_narration_mode in AMBIENT_NARRATION_MODES
				else 0
			)
			self._ambient_mode_choice.SetSelection(a_idx)

			door_choices = [DOOR_MODE_LABELS[k] for k in DOOR_MODES]
			self._door_mode_choice = helper.addLabeledControl(
				_("換視窗時門:"),
				wx.Choice,
				choices=door_choices,
			)
			d_idx = DOOR_MODES.index(prefs.door_mode) if prefs.door_mode in DOOR_MODES else 0
			self._door_mode_choice.SetSelection(d_idx)

			self._room_isolation_cb = helper.addItem(
				wx.CheckBox(self, label=_("跨房隔音"))
			)
			self._room_isolation_cb.SetValue(prefs.room_isolation_enabled)

			self._meeting_mute_cb = helper.addItem(
				wx.CheckBox(self, label=_("開會自動靜音"))
			)
			self._meeting_mute_cb.SetValue(prefs.meeting_auto_mute)

			self._vocal_cooldown_spin = helper.addLabeledControl(
				_("叫聲間隔秒數:"),
				wx.SpinCtrl,
				value=str(int(round(prefs.passive_vocal_cooldown_sec))),
				min=0,
				max=180,
				initial=int(round(prefs.passive_vocal_cooldown_sec)),
			)

			self._output_devices = get_available_output_devices()
			dev_choices = [name for _did, name in self._output_devices]
			self._output_device_choice = helper.addLabeledControl(
				_("貓咪喇叭:"),
				wx.Choice,
				choices=dev_choices,
			)
			dev_ids = [did for did, _name in self._output_devices]
			dev_idx = dev_ids.index(prefs.output_device) if prefs.output_device in dev_ids else 0
			self._output_device_choice.SetSelection(dev_idx)

			self._narration_cb = helper.addItem(wx.CheckBox(self, label=_("說話旁白")))
			self._narration_cb.SetValue(prefs.narration_enabled)

			self._mischief_cb = helper.addItem(wx.CheckBox(self, label=_("踩鍵盤搗蛋")))
			self._mischief_cb.SetValue(prefs.keyboard_mischief_enabled)

			self._zoomies_cb = helper.addItem(wx.CheckBox(self, label=_("半夜跑酷暴衝")))
			self._zoomies_cb.SetValue(prefs.midnight_zoomies_enabled)

			self._birthday_ctrl = helper.addLabeledControl(
				_("主人生日:"),
				wx.TextCtrl,
				value=prefs.owner_birthday,
			)

			self._sounds_dir_ctrl = helper.addLabeledControl(
				_("自訂音效夾:"),
				wx.TextCtrl,
				value=prefs.custom_sounds_dir,
			)
			browse_btn = helper.addItem(wx.Button(self, label=_("選音效夾")))
			browse_btn.Bind(wx.EVT_BUTTON, self._on_browse_sounds)
			open_btn = helper.addItem(wx.Button(self, label=_("開音效夾")))
			open_btn.Bind(wx.EVT_BUTTON, self._on_open_sounds_folder)
			log_btn = helper.addItem(wx.Button(self, label=_("開紀錄檔")))
			log_btn.Bind(wx.EVT_BUTTON, self._on_open_event_log)

			overlay_size_choices = [OVERLAY_SIZE_LABELS[k] for k in OVERLAY_SIZES]
			self._overlay_size_choice = helper.addLabeledControl(
				_("桌面小貓:"),
				wx.Choice,
				choices=overlay_size_choices,
			)
			os_idx = OVERLAY_SIZES.index(prefs.overlay_size) if prefs.overlay_size in OVERLAY_SIZES else 0
			self._overlay_size_choice.SetSelection(os_idx)

			overlay_theme_choices = [OVERLAY_THEME_LABELS[k] for k in OVERLAY_THEMES]
			self._overlay_theme_choice = helper.addLabeledControl(
				_("小貓配色:"),
				wx.Choice,
				choices=overlay_theme_choices,
			)
			ot_idx = OVERLAY_THEMES.index(prefs.overlay_theme) if prefs.overlay_theme in OVERLAY_THEMES else 0
			self._overlay_theme_choice.SetSelection(ot_idx)

			self._overlay_caption_cb = helper.addItem(wx.CheckBox(self, label=_("大字字幕")))
			self._overlay_caption_cb.SetValue(prefs.overlay_caption)

		def _on_preset_changed(self, event: wx.Event) -> None:
			"""挑選常駐場景預設時，立即同步預覽面板上的音量、避讓、門禁與冷卻數值。"""
			idx = max(0, self._preset_choice.GetSelection())
			if idx >= len(self._preset_keys):
				return
			preset_id = self._preset_keys[idx]
			cfg = COMPANION_PRESET_CONFIGS.get(preset_id)
			if not cfg:
				return
			self._volume_slider.SetValue(int(round(float(cfg["master_volume"]) * 100)))  # type: ignore[arg-type]
			self._duck_slider.SetValue(int(round(float(cfg["ducking_ratio"]) * 100)))  # type: ignore[arg-type]
			p_val = str(cfg["presence_level"])
			if p_val in PRESENCE_LEVELS:
				self._presence_choice.SetSelection(PRESENCE_LEVELS.index(p_val))
			a_val = str(cfg["ambient_narration_mode"])
			if a_val in AMBIENT_NARRATION_MODES:
				self._ambient_mode_choice.SetSelection(AMBIENT_NARRATION_MODES.index(a_val))
			d_val = str(cfg["door_mode"])
			if d_val in DOOR_MODES:
				self._door_mode_choice.SetSelection(DOOR_MODES.index(d_val))
			self._room_isolation_cb.SetValue(bool(cfg["room_isolation_enabled"]))
			self._meeting_mute_cb.SetValue(bool(cfg["meeting_auto_mute"]))
			self._mischief_cb.SetValue(bool(cfg["keyboard_mischief_enabled"]))
			self._zoomies_cb.SetValue(bool(cfg["midnight_zoomies_enabled"]))
			self._vocal_cooldown_spin.SetValue(int(round(float(cfg["passive_vocal_cooldown_sec"]))))  # type: ignore[arg-type]

		def _on_browse_sounds(self, event: wx.Event) -> None:
			"""開啟資料夾選擇器，讓玩家方便指定下載好的真實貓叫 .wav 資料夾。"""
			with wx.DirDialog(self, _("選擇放有 .wav 貓咪錄音的資料夾")) as dlg:
				if dlg.ShowModal() == wx.ID_OK:
					self._sounds_dir_ctrl.SetValue(dlg.GetPath())

		def _on_open_sounds_folder(self, event: wx.Event) -> None:
			"""一鍵開啟目前設定或內建的音效資料夾，方便直接把真實貓叫 .wav 檔丟進去。"""
			ctrl = _ACTIVE_CONTROLLER
			target = (self._sounds_dir_ctrl.GetValue() or "").strip()
			if not target and ctrl is not None:
				target = ctrl.audio.sounds_dir
			if target:
				os.makedirs(target, exist_ok=True)
				try:
					os.startfile(target)  # type: ignore[attr-defined]
				except Exception:
					pass

		def _on_open_event_log(self, event: wx.Event) -> None:
			"""沖刷暫存並開啟電子貓專屬事件紀錄檔，方便直接檢視所有發生過的事件與原因。"""
			ctrl = _ACTIVE_CONTROLLER
			if ctrl is None:
				return
			ctrl.open_event_log_file(launch=True)

		def onSave(self) -> None:
			"""按下 NVDA 設定的確定或套用時，立刻把所有設定寫入電子貓並生效。"""
			ctrl = _ACTIVE_CONTROLLER
			if ctrl is None:
				return
			p_idx = max(0, self._presence_choice.GetSelection())
			w_idx = max(0, self._weather_choice.GetSelection())
			a_idx = max(0, self._ambient_mode_choice.GetSelection())
			d_idx = max(0, self._door_mode_choice.GetSelection())
			preset_idx = max(0, self._preset_choice.GetSelection())
			selected_preset = self._preset_keys[preset_idx] if preset_idx < len(self._preset_keys) else "daily_cozy"
			dev_idx = max(0, self._output_device_choice.GetSelection())
			selected_dev = self._output_devices[dev_idx][0] if dev_idx < len(self._output_devices) else ""
			os_idx = max(0, self._overlay_size_choice.GetSelection())
			ot_idx = max(0, self._overlay_theme_choice.GetSelection())
			ctrl.apply_settings(
				master_volume=self._volume_slider.GetValue() / 100.0,
				ducking_ratio=self._duck_slider.GetValue() / 100.0,
				presence_level=PRESENCE_LEVELS[p_idx],
				weather_mode=WEATHER_MODES[w_idx],
				narration_enabled=self._narration_cb.GetValue(),
				keyboard_mischief_enabled=self._mischief_cb.GetValue(),
				midnight_zoomies_enabled=self._zoomies_cb.GetValue(),
				owner_birthday=self._birthday_ctrl.GetValue(),
				custom_sounds_dir=self._sounds_dir_ctrl.GetValue(),
				ambient_narration_mode=AMBIENT_NARRATION_MODES[a_idx],
				room_isolation_enabled=self._room_isolation_cb.GetValue(),
				door_mode=DOOR_MODES[d_idx],
				companion_preset=selected_preset,
				meeting_auto_mute=self._meeting_mute_cb.GetValue(),
				output_device=selected_dev,
				passive_vocal_cooldown_sec=float(self._vocal_cooldown_spin.GetValue()),
				overlay_size=OVERLAY_SIZES[os_idx],
				overlay_theme=OVERLAY_THEMES[ot_idx],
				overlay_caption=self._overlay_caption_cb.GetValue(),
			)
