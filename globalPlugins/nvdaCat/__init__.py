"""NVDA 桌面電子貓 2.0（活體搞怪版）外掛進入點。

這個檔案負責把電子貓安全地接進 NVDA：
1. 所有事件監聽（切換視窗、鍵盤按下）都在幾微秒內完成並立刻交棒給 NVDA，絕不卡頓。
2. 所有視窗對話框與語音播報都回到 NVDA 主執行緒安全執行。
3. 使用 NVDA 官方擴充點（pre_speech、decide_handleRawKey）實作語音避讓與按鍵感知。
4. 在 NVDA 結束或重載外掛時，乾淨卸載掛鉤並自動存檔。
"""

from __future__ import annotations

import threading

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當外掛放在 NVDA scratchpad 測試資料夾或單元測試執行時，直接回傳原始文字。"""
		return text

try:
	import globalPluginHandler
	import gui
	import inputCore
	import logHandler
	from scriptHandler import script
	from speech.extensions import pre_speech
	from speech.priorities import SpeechPriority
	import ui
	import wx
	_NVDA_AVAILABLE = True
except ImportError:
	_NVDA_AVAILABLE = False


SCRCAT_NVDA_CAT = _("NVDA 電子貓")

if _NVDA_AVAILABLE:
	from .audio_engine import _com_init_mta, _com_uninit
	from .cat_overlay import CatOverlayManager
	from .context_watcher import is_noisy_system_notification
	from .interactions import CatController
	from .system_sensors import SystemSensorReader
	from .ui_panel import CatInteractionDialog, register_settings_controller

	try:
		import controlTypes
	except Exception:
		controlTypes = None  # type: ignore[assignment]

	try:
		from .ui_panel import CatSettingsPanel
		from gui.settingsDialogs import NVDASettingsDialog
	except Exception:
		CatSettingsPanel = None  # type: ignore[assignment]
		NVDASettingsDialog = None  # type: ignore[assignment]

	class GlobalPlugin(globalPluginHandler.GlobalPlugin):
		"""NVDA 全域外掛主類別，負責掛載互動面板、設定頁、無鎖系統事件與背景排程。"""

		def __init__(self) -> None:
			super().__init__()
			self._stop_event = threading.Event()
			self._controller = CatController(
				speak_callback=self._speak_from_any_thread,
				system_sensors=SystemSensorReader(),
			)
			# 只在正式 NVDA 執行環境允許背景抓取當地真實即時天氣、附近地圖店家與 GitHub 新版更新
			self._controller.live_weather.allow_network = True
			self._controller.wander_map.allow_network = True
			self._controller.live_weather.set_location_callback(
				lambda lat, lon, _city: self._controller.wander_map.refresh_places_async(lat, lon)
			)
			self._controller.live_weather.trigger_background_refresh()
			self._overlay = CatOverlayManager()
			self._controller.set_visual_callbacks(
				on_visual=self._overlay.update_visual,
				on_config=self._overlay.configure,
			)
			prefs = self._controller.profile.preferences
			self._overlay.configure(prefs.overlay_size, prefs.overlay_theme, prefs.overlay_caption)
			self._controller.updater.allow_network = True
			self._controller.updater.on_update_ready = lambda info: wx.CallAfter(self._prompt_install_update, info)
			self._controller.updater.on_check_status = lambda msg: self._speak_from_any_thread(msg, False)
			today_str = self._controller.personality.date_provider()
			if self._controller.life.auto_update_enabled and self._controller.life.last_update_check_date != today_str:
				self._controller.life.last_update_check_date = today_str
				self._controller.mark_dirty()
				self._controller.updater.check_async(manual=False)
			self._panel_dialog = None
			self._tools_menu = None
			self._tools_menu_item = None
			self._settings_registered = False

			register_settings_controller(self._controller)
			self._install_settings_panel()

			# 把「NVDA 電子貓互動面板」加進 NVDA 系統選單 -> 工具，不想記任何快捷鍵也能直接開
			self._install_tools_menu_item()

			# 註冊 NVDA 語音前通知與原始按鍵擴充點
			pre_speech.register(self._on_pre_speech)
			inputCore.decide_handleRawKey.register(self._on_raw_key)

			# 啟動輕量級背景排程執行緒，每 0.25 秒醒來消化排隊事件並檢查番茄鐘與生活節奏
			self._scheduler_thread = threading.Thread(
				target=self._scheduler_loop,
				name="nvdaCat-Scheduler",
				daemon=True,
			)
			self._scheduler_thread.start()

			# 如果是第一次啟動還沒領養過，等主視窗就緒後彈出親切的取名抽卡視窗；
			# 如果已經領養過，先迎接主人回家再檢查今天是不是生日或特別節日
			if self._controller.needs_adoption:
				wx.CallAfter(self._prompt_first_adoption)
			else:
				wx.CallAfter(self._on_returning_startup)

		def _on_returning_startup(self) -> None:
			"""老朋友打開 NVDA 時，統一交給 handle_returning_startup 避免重複迎接。"""
			if self._stop_event.is_set():
				return
			try:
				from . import life_service
				life_service.handle_returning_startup(self._controller)
			except Exception:
				self._controller.check_welcome_home()
			self._controller.check_special_occasion()

		def _prompt_install_update(self, info) -> None:
			"""背景下載完成新版後跳出確認框，讓使用者決定是否立即安裝並重啟 NVDA。"""
			if self._stop_event.is_set():
				return
			parent = getattr(gui, "mainFrame", None)
			if parent is None:
				return
			try:
				gui.mainFrame.prePopup()
				dlg = wx.MessageDialog(
					parent=parent,
					message=_("已自動下載新版 NVDA 電子貓 v{ver}！要現在安裝並重新啟動 NVDA 嗎？").format(ver=info.version),
					caption=_("發現新版電子貓"),
					style=wx.YES_NO | wx.ICON_INFORMATION,
				)
				try:
					choice = dlg.ShowModal()
				finally:
					dlg.Destroy()
			except Exception:
				return
			finally:
				try:
					gui.mainFrame.postPopup()
				except Exception:
					pass

			if choice == wx.ID_YES:
				from .update_service import install_downloaded_addon
				ok, msg = install_downloaded_addon(info.downloaded_path)
				self._speak_from_any_thread(msg, urgent=True)
				if ok:
					try:
						import core
						core.restart()
					except Exception:
						pass

		def _install_settings_panel(self) -> None:
			"""把電子貓設定頁放進 NVDA 設定視窗裡。"""
			try:
				if (
					CatSettingsPanel is not None
					and NVDASettingsDialog is not None
					and CatSettingsPanel not in NVDASettingsDialog.categoryClasses
				):
					NVDASettingsDialog.categoryClasses.append(CatSettingsPanel)
					self._settings_registered = True
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat settings panel register skipped: {err}")

		def _install_tools_menu_item(self) -> None:
			"""在 NVDA 工具選單加入電子貓互動面板項目，讓玩家完全免記熱鍵就能操作。"""
			try:
				sys_tray = getattr(getattr(gui, "mainFrame", None), "sysTrayIcon", None)
				tools_menu = getattr(sys_tray, "toolsMenu", None)
				if sys_tray is not None and tools_menu is not None:
					item = tools_menu.Append(wx.ID_ANY, _("NVDA 電子貓互動面板(&C)..."))
					sys_tray.Bind(wx.EVT_MENU, self._on_open_panel_menu, item)
					self._tools_menu = tools_menu
					self._tools_menu_item = item
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat toolsMenu register skipped: {err}")

		def _on_open_panel_menu(self, evt) -> None:
			"""從 NVDA 工具選單點選開啟電子貓互動面板。"""
			self._open_interaction_panel()

		def _on_panel_closed(self) -> None:
			"""面板關閉後清除視窗指標，方便下次重新開啟。"""
			self._panel_dialog = None

		def _open_interaction_panel(self) -> None:
			"""打開單一平坦的電子貓互動面板，把焦點自動移到清單上。"""
			if self._stop_event.is_set():
				return
			if self._panel_dialog is not None:
				try:
					self._panel_dialog.refresh_actions(keep_selection=True)
					self._panel_dialog.Raise()
					self._panel_dialog.action_list.SetFocus()
					return
				except Exception:
					self._panel_dialog = None

			parent = getattr(gui, "mainFrame", None)
			if parent is None:
				return
			try:
				gui.mainFrame.prePopup()
				dialog = CatInteractionDialog(
					parent=parent,
					controller=self._controller,
					on_closed=self._on_panel_closed,
				)
				self._panel_dialog = dialog
				dialog.Raise()
				dialog.Show()
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat panel open error: {err}")
			finally:
				try:
					gui.mainFrame.postPopup()
				except Exception:
					pass

		def _speak_from_any_thread(self, text: str, urgent: bool = False) -> None:
			"""不管從哪個背景執行緒呼叫，都安全切回 NVDA 主執行緒進行語音播報。"""
			if self._stop_event.is_set() or not text:
				return
			priority = SpeechPriority.NOW if urgent else SpeechPriority.NORMAL
			try:
				wx.CallAfter(self._safe_ui_message, text, priority)
			except Exception:
				pass

		def _safe_ui_message(self, text: str, priority: SpeechPriority) -> None:
			"""在主執行緒呼叫 ui.message 並預先通知音效引擎壓低貓咪音量。"""
			if self._stop_event.is_set():
				return
			self._controller.audio.notify_speech_active(hold_seconds=2.2)
			ui.message(text, speechPriority=priority)

		def _prompt_first_adoption(self) -> None:
			"""首次領養時顯示簡單的輸入框讓玩家替貓咪取名字，接著自動抽卡並報讀結果。"""
			if self._stop_event.is_set():
				return
			parent = getattr(gui, "mainFrame", None)
			if parent is None:
				self._controller.adopt_cat(_("小橘"))
				return
			try:
				gui.mainFrame.prePopup()
				dialog = wx.TextEntryDialog(
					parent=parent,
					message=_("歡迎領養你的 NVDA 電子貓！請幫牠取一個名字："),
					caption=_("領養電子貓"),
					value=_("小橘"),
				)
				try:
					if dialog.ShowModal() == wx.ID_OK:
						chosen_name = dialog.GetValue()
					else:
						chosen_name = _("小橘")
				finally:
					dialog.Destroy()
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat adoption dialog skipped: {err}")
				chosen_name = _("小橘")
			finally:
				try:
					gui.mainFrame.postPopup()
				except Exception:
					pass

			self._controller.adopt_cat(chosen_name)

		def _on_pre_speech(
			self,
			speechSequence=None,
			symbolLevel=None,
			priority=None,
		) -> None:
			"""NVDA 每次準備說話時立刻通知音效引擎壓低音量，確保報讀永遠清晰。"""
			self._controller.audio.notify_speech_active(hold_seconds=1.8)

		def _on_raw_key(
			self,
			vkCode: int = 0,
			scanCode: int = 0,
			extended: bool = False,
			pressed: bool = False,
		) -> bool:
			"""微秒級無鎖監聽：放開鍵零成本放行，按下鍵也只丟進背景佇列就立刻回傳 True。"""
			if not pressed:
				return True
			try:
				self._controller.enqueue_raw_key(vkCode, pressed)
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat raw key enqueue error: {err}")
				self._controller.event_logger.log("ERROR", "raw_key_enqueue_error", str(err))
			return True

		def event_foreground(self, obj, nextHandler) -> None:
			"""微秒級無鎖監聽：只記下程式名稱、標題與視窗類別丟進背景佇列，立刻交棒。"""
			try:
				app_module = getattr(obj, "appModule", None)
				app_name = getattr(app_module, "appName", "") or ""
				window_title = getattr(obj, "name", "") or ""
				window_class = getattr(obj, "windowClassName", "") or ""
				self._controller.enqueue_foreground_change(app_name, window_title, window_class)
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat foreground enqueue error: {err}")
				self._controller.event_logger.log("ERROR", "foreground_enqueue_error", str(err))
			finally:
				nextHandler()

		def event_gainFocus(self, obj, nextHandler) -> None:
			"""微秒級無鎖監聽：偵測焦點是否在密碼欄位，立刻通知背景停用搗蛋並交棒給 NVDA。"""
			try:
				is_protected = False
				if controlTypes is not None:
					states = getattr(obj, "states", None)
					protected_flag = getattr(getattr(controlTypes, "State", None), "PROTECTED", None)
					if states is not None and protected_flag is not None and protected_flag in states:
						is_protected = True
				self._controller.enqueue_focus_change(is_protected)
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat focus enqueue error: {err}")
				self._controller.event_logger.log("ERROR", "focus_enqueue_error", str(err))
			finally:
				nextHandler()

		def event_alert(self, obj, nextHandler) -> None:
			"""微秒級無鎖監聽：捕捉系統彈窗或警示訊息並交給背景處理，立刻交棒給 NVDA。"""
			try:
				app_module = getattr(obj, "appModule", None)
				app_name = getattr(app_module, "appName", "") or ""
				window_class = getattr(obj, "windowClassName", "") or ""
				text = getattr(obj, "name", "") or ""
				self._controller.enqueue_system_notification(
					app_name,
					text,
					app_name=app_name,
					window_class=window_class,
				)
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat alert enqueue error: {err}")
				self._controller.event_logger.log("ERROR", "alert_enqueue_error", str(err))
			finally:
				nextHandler()

		def event_UIA_notification(
			self,
			obj,
			nextHandler,
			displayString=None,
			activityId=None,
			**kwargs,
		) -> None:
			"""微秒級無鎖監聽：過濾終端機輸出等高頻雜訊後，才捕捉真正 Windows UIA 通知，並聚合記下雜訊統計。"""
			try:
				app_module = getattr(obj, "appModule", None)
				app_name = getattr(app_module, "appName", "") or ""
				window_class = getattr(obj, "windowClassName", "") or ""
				source = str(activityId or "")
				text = str(displayString or "")
				if is_noisy_system_notification(
					source,
					text,
					app_name=app_name,
					window_class=window_class,
				):
					self._controller.event_logger.record_filtered_noise(
						"noisy_uia",
						category="NOTIFY",
						summary="已攔截終端機或高頻雜訊 UIA 通知",
						source=source,
						app=app_name,
						cls=window_class,
					)
				else:
					self._controller.enqueue_system_notification(
						source,
						text,
						app_name=app_name,
						window_class=window_class,
					)
			except Exception as err:
				logHandler.log.debugWarning(f"nvdaCat UIA notification enqueue error: {err}")
				self._controller.event_logger.log("ERROR", "uia_notification_enqueue_error", str(err))
			finally:
				nextHandler()

		def _scheduler_loop(self) -> None:
			"""背景排程迴圈，預先初始化 COM 並依待處理需求自適應調整休眠時間。"""
			com_init = _com_init_mta()
			try:
				while not self._stop_event.wait(self._controller.get_recommended_tick_interval()):
					try:
						self._controller.tick_background()
					except Exception as err:
						logHandler.log.debugWarning(f"nvdaCat background tick error: {err}")
						self._controller.event_logger.log("ERROR", "background_tick_error", str(err))
			finally:
				_com_uninit(com_init)

		@script(
			description=_("打開 NVDA 電子貓互動面板（用上下鍵挑選、Enter 執行）"),
			category=SCRCAT_NVDA_CAT,
			gesture="kb:NVDA+alt+c",
		)
		def script_openCatPanel(self, gesture) -> None:
			"""唯一主要快捷鍵（NVDA+Alt+C）：打開整合全部動作的電子貓互動面板。"""
			wx.CallAfter(self._open_interaction_panel)

		@script(
			description=_("大喊不行阻止電子貓搗蛋"),
			category=SCRCAT_NVDA_CAT,
			gesture="kb:NVDA+alt+x",
		)
		def script_shoutStop(self, gesture) -> None:
			"""緊急喊停快捷鍵（NVDA+Alt+X）：聽到推杯子前兆時一秒內阻止牠。"""
			self._controller.shout_stop()

		# 以下為進階選用指令：預設不綁定熱鍵免得難記，想設單鍵的使用者可自行到 NVDA 輸入手勢設定
		@script(
			description=_("直接呼叫電子貓過來"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_callCat(self, gesture) -> None:
			"""直接呼叫貓咪過來。"""
			self._controller.call_cat()

		@script(
			description=_("直接搖零食袋召喚電子貓"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_shakeTreatBag(self, gesture) -> None:
			"""直接搖零食袋召喚貓咪。"""
			self._controller.shake_treat_bag()

		@script(
			description=_("直接摸電子貓"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_petCat(self, gesture) -> None:
			"""直接摸貓咪目前選擇的部位。"""
			self._controller.pet_cat()

		@script(
			description=_("直接切換電子貓專注模式"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_toggleFocusMode(self, gesture) -> None:
			"""直接切換專注模式。"""
			self._controller.toggle_focus_mode()

		@script(
			description=_("直接查詢電子貓狀態與禮物圖鑑"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_queryStatus(self, gesture) -> None:
			"""直接查詢貓咪心情、親密度、個性養成與禮物收藏。"""
			self._controller.query_status()

		@script(
			description=_("直接切換電子貓簡短旁白或純真實音效模式"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_toggleNarration(self, gesture) -> None:
			"""直接切換簡短白話旁白與純音效雙模式。"""
			self._controller.toggle_narration()

		@script(
			description=_("直接餵電子貓吃正餐"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_feedMeal(self, gesture) -> None:
			"""直接餵貓咪吃乾乾喝水。"""
			self._controller.feed_meal()

		@script(
			description=_("直接一鍵整理房間（清貓砂、補水、添乾乾、換貓抓板、扶杯子）"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_careRoutine(self, gesture) -> None:
			"""直接一鍵整理房間（清貓砂、補水、添乾乾、換貓抓板、扶杯子）。"""
			self._controller.tidy_room()

		@script(
			description=_("直接切換摸電子貓的部位"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_cyclePetZone(self, gesture) -> None:
			"""直接切換摸頭頂、下巴、背上或肚子。"""
			self._controller.cycle_pet_zone()

		@script(
			description=_("直接切換電子貓存在感強度"),
			category=SCRCAT_NVDA_CAT,
		)
		def script_cyclePresenceLevel(self, gesture) -> None:
			"""直接切換黏人高存在感、自然適中或低調安靜。"""
			self._controller.cycle_presence_level()

		def terminate(self) -> None:
			"""NVDA 關閉或重新載入外掛時，移除設定頁、工具選單、關閉面板、卸載所有掛鉤並保存進度。"""
			self._stop_event.set()
			if self._settings_registered and NVDASettingsDialog is not None and CatSettingsPanel is not None:
				try:
					if CatSettingsPanel in NVDASettingsDialog.categoryClasses:
						NVDASettingsDialog.categoryClasses.remove(CatSettingsPanel)
				except Exception:
					pass
				self._settings_registered = False
			register_settings_controller(None)
			if self._panel_dialog is not None:
				try:
					self._panel_dialog.Destroy()
				except Exception:
					pass
				self._panel_dialog = None
			if self._tools_menu is not None and self._tools_menu_item is not None:
				try:
					self._tools_menu.Remove(self._tools_menu_item)
				except Exception:
					pass
				self._tools_menu = None
				self._tools_menu_item = None
			try:
				pre_speech.unregister(self._on_pre_speech)
			except Exception:
				pass
			try:
				inputCore.decide_handleRawKey.unregister(self._on_raw_key)
			except Exception:
				pass
			if self._scheduler_thread.is_alive():
				self._scheduler_thread.join(timeout=1.0)
			try:
				self._overlay.close()
			except Exception:
				pass
			self._controller.shutdown()
			super().terminate()
