"""聽覺互動總控制器：串接貓咪檔案、情緒引擎、環境感知、混亂導演與 3D 音效。

這個模組把所有零組件組裝起來，處理玩家的每一個指令與電腦環境事件：
1. 決定什麼時候播什麼音效、要不要唸出超短白話旁白。
2. 播放影片或音樂時自動靜音避讓一般小動作，只在重大事件（例如禮物、抱怨、喊停前兆）才提醒。
3. 專注模式期間完全安靜守護，解除時依照冷落時間長短讓貓咪撒嬌或抱怨。
4. 確保執行任何操作後都會把貓咪進度存檔下來。
"""

from __future__ import annotations

import copy
import os
import queue
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .audio_engine import AudioEngine, get_available_output_devices
from .cat_brain import CatBrain
from .cat_profile import (
	ACCESSORY_CATALOG,
	ACCESSORY_IDS,
	AMBIENT_NARRATION_LABELS,
	AMBIENT_NARRATION_MODES,
	COMPANION_PRESETS,
	COMPANION_PRESET_CONFIGS,
	COMPANION_PRESET_LABELS,
	CatProfile,
	DECOR_CATALOG,
	DOOR_MODES,
	DOOR_MODE_LABELS,
	GIFT_CATALOG,
	PET_ZONES,
	PET_ZONE_LABELS,
	PRESENCE_LABELS,
	PRESENCE_LEVELS,
	ROOM_DECOR_SLOTS,
	ROOM_SPOTS,
	SPOT_ACOUSTICS,
	TRICK_CATALOG,
	WEATHER_LABELS,
	WEATHER_MODES,
	draw_random_cat,
	normalize_birthday_str,
)
from .chaos_director import ChaosDirector
from .context_watcher import (
	ContextWatcher,
	EventRateBreaker,
	NON_TYPING_VK_CODES,
	ROOM_LABELS,
	get_territory_for_category,
	is_noisy_system_notification,
)
from .cuddle_game import CuddleRhythmSession
from .economy import (
	DECOR_SHOP_META,
	EconomyEngine,
	EconomyState,
	ROOM_ZONE_ORDER,
)
from .event_logger import CatEventLogger, resolve_default_log_path
from .fetch_game import FETCH_DIRECTIONS, FETCH_TOYS, FetchGameSession
from .hide_seek import HideAndSeekSession
from .life_features import LifeFeaturesState, classify_system_sound_event
from . import life_service
from .living_events import LIVING_EVENT_CATALOG, LivingEventSelector
from . import menu_builder
from . import care_service
from .personality_engine import PersonalityEngine, PersonalityState
from . import shop_service
from .storage import CURRENT_SCHEMA_VERSION, CatStorage, migrate_payload
from .system_sensors import SystemSensorReader
from .update_service import AddonUpdateService, get_installed_addon_version
from .visual_catalog import (
	OVERLAY_SIZES,
	OVERLAY_THEMES,
	resolve_visual_for_cue,
	resolve_visual_for_event,
)
from .wand_game import WandGameSession
from .wander_service import RealMapWanderService
from .weather_service import LiveWeatherService, describe_room_by_placed_decor
from .world_state import RoomWorldState, WorldEngine

try:
	import logHandler
except Exception:
	logHandler = None  # type: ignore[assignment]

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


SpeakCallback = Callable[[str, bool], None]


class CatController:
	"""統一調度電子貓所有行為、互動回饋與背景事件的中央控制器。"""

	def __init__(
		self,
		storage: Optional[CatStorage] = None,
		audio: Optional[AudioEngine] = None,
		speak_callback: Optional[SpeakCallback] = None,
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
		hour_provider: Optional[Callable[[], int]] = None,
		date_provider: Optional[Callable[[], str]] = None,
		system_sensors: Optional[SystemSensorReader] = None,
		event_logger: Optional[CatEventLogger] = None,
	):
		self.storage = storage or CatStorage()
		self.rng = rng or random.Random()
		self.clock = clock or time.time
		self.speak_callback = speak_callback or (lambda text, urgent=False: None)
		self._lock = threading.RLock()

		# 音效執行緒使用獨立子亂數器，避免與背景邏輯執行緒無鎖競爭同一個 random.Random 狀態
		audio_rng = random.Random(self.rng.randint(0, 2**31 - 1))
		self.audio = audio or AudioEngine(rng=audio_rng, clock=self.clock)
		self.event_logger = event_logger or CatEventLogger(
			log_path=resolve_default_log_path(self.storage.save_path),
			clock=self.clock,
			async_write=(getattr(self.audio, "_worker", None) is not None),
		)
		self.audio.set_event_logger(self.event_logger)
		self.context = ContextWatcher(clock=self.clock)
		self.chaos = ChaosDirector(rng=self.rng, clock=self.clock)
		self.living_events = LivingEventSelector()
		self.system_sensors = system_sensors

		self.needs_adoption: bool = False
		self._loaded_schema_version: int = CURRENT_SCHEMA_VERSION
		self._extra_top_fields: Dict[str, Any] = {}
		self._migrated_on_load: bool = False
		self.profile, initial_state, initial_world, initial_brain, initial_economy = self._load_or_init()
		self.life: LifeFeaturesState = LifeFeaturesState.from_dict(self._extra_top_fields.pop("life", None))
		raw_cats_list = self._extra_top_fields.pop("cats", None)
		raw_active_idx = self._extra_top_fields.pop("active_cat_index", 0)
		# 即時當地天氣服務：純背景執行緒抓取＋30 分鐘快取，預設不阻塞主執行緒；單元測試可關閉網路
		self.live_weather = LiveWeatherService(clock=self.clock, rng=self.rng, allow_network=False)
		# 真實地圖周邊店家服務：外出遊蕩時帶回不同店家戰利品；單元測試預設關閉網路
		self.wander_map = RealMapWanderService(clock=self.clock, rng=self.rng, allow_network=False)
		# GitHub Release 背景自動更新服務；單元測試預設關閉網路
		self.updater = AddonUpdateService(current_version=get_installed_addon_version(), allow_network=False)
		# 弱視友善桌面小貓浮動視窗回呼（預設未掛載，零效能開銷）
		self._visual_callback: Optional[Callable[..., None]] = None
		self._visual_config_callback: Optional[Callable[[str, str, bool], None]] = None
		self._startup_away_seconds: float = 0.0
		if initial_state is not None and initial_state.last_interaction_ts > 0:
			self._startup_away_seconds = max(0.0, self.clock() - initial_state.last_interaction_ts)

		self.economy = EconomyEngine(state=initial_economy)
		if self.economy.state.last_companion_ts <= 0.0:
			self.economy.state.last_companion_ts = self.clock()
		self.personality = PersonalityEngine(
			profile=self.profile,
			state=initial_state,
			rng=self.rng,
			clock=self.clock,
			hour_provider=hour_provider,
			date_provider=date_provider,
		)
		self.world = WorldEngine(state=initial_world, rng=self.rng, clock=self.clock)
		self.brain = CatBrain(state_dict=initial_brain, rng=self.rng, clock=self.clock, profile=self.profile)
		# 真多貓家庭名冊：每擴增一個房間區域才能多養一隻，且每隻貓皆擁有完整獨立的大腦、性格、生活與相簿
		self._cat_roster: List[Dict[str, Any]] = []
		self._active_cat_index: int = 0
		self._init_cat_roster(raw_cats_list, raw_active_idx, hour_provider, date_provider)
		self.world.update_environment(
			self.personality.hour_provider(),
			self.personality.get_effective_weather(self.profile.preferences.weather_mode),
			self.clock(),
			water_decay_factor=self.economy.get_facility_decay_factor("water"),
			unlocked_zones=self.economy.state.unlocked_zones,
		)
		self.audio.set_volume(self.profile.preferences.master_volume)
		self.audio.set_ducking_ratio(self.profile.preferences.ducking_ratio)
		self.audio.set_room_scale(self.economy.get_room_acoustic_scale())
		self.audio.set_custom_sounds_dir(self.profile.preferences.custom_sounds_dir)
		self.audio.set_output_device(self.profile.preferences.output_device)
		self.audio.set_passive_vocal_cooldown(self.profile.preferences.passive_vocal_cooldown_sec)
		self.rate_breaker = EventRateBreaker(clock=self.clock, on_trip=self._on_rate_breaker_trip)

		# 有界背景事件佇列：讓 NVDA 鍵盤與視窗勾子在幾微秒內放行，極端事件風暴時丟棄最舊項目避免累積
		self._event_queue: queue.Queue = queue.Queue(maxsize=256)
		self._dirty: bool = False
		self._soft_dirty: bool = False
		self._last_flush_ts: float = self.clock()
		self._last_soft_flush_ts: float = self.clock()
		self._last_home_greet_ts: float = -9999.0
		self._pomodoro_end_ts: Optional[float] = None
		self._pomodoro_minutes: int = 25
		self._sleep_purr_end_ts: Optional[float] = None
		self._sleep_purr_minutes: int = 15
		self._next_sleep_pulse_ts: float = 0.0
		self._lounge_together_end_ts: Optional[float] = None
		self._lounge_together_minutes: int = 5
		self._next_lounge_pulse_ts: float = 0.0
		# 完美順毛連段追蹤：記下最近摸過的部位與時間，連續「下巴→背上→頭頂」才算達成
		self._stroke_chain: List[Tuple[str, float]] = []
		self._next_knead_check_ts: float = 0.0

		now = self.clock()
		newbie_mult = 1.35 if self._is_newbie_grace_active(now) else 1.0
		self._next_ambient_ts = now + self.personality.compute_next_ambient_delay_sec(
			False,
			presence_level=self.profile.preferences.presence_level,
		) * newbie_mult
		self._next_care_check_ts = now + 240.0
		self._next_gift_ts = now + 900.0
		self._next_mischief_ts = now + 420.0
		self._next_theater_ts = now + 660.0
		self._next_world_step_ts = now + 90.0
		self._next_brain_arc_ts = now + self._compute_next_brain_delay()
		self._next_sensor_poll_ts = now + 45.0
		self._next_rest_breath_ts = now + 180.0
		self._next_visit_check_ts = now + self.rng.uniform(45.0, 90.0) * newbie_mult
		self._last_care_reminder_ts = -9999.0
		self._last_late_night_nudge_ts = -9999.0
		self._next_neighbor_ts = now + self.rng.uniform(1500.0, 3000.0)
		if self._migrated_on_load:
			self.save_state()
		prefs = self.profile.preferences
		self._log_event(
			"SYSTEM",
			"startup",
			f"電子貓控制器啟動：{self.profile.name}",
			preset=prefs.companion_preset,
			presence=prefs.presence_level,
			door=prefs.door_mode,
			isolation=prefs.room_isolation_enabled,
			meeting_mute=prefs.meeting_auto_mute,
			vocal_cd=prefs.passive_vocal_cooldown_sec,
			output_device=prefs.output_device or "NVDA_DEFAULT",
			log_path=self.event_logger.log_path,
		)

	def mark_dirty(self) -> None:
		"""標記重要狀態有變動，交由背景排程定期寫檔，不阻塞操作瞬間。"""
		self._dirty = True

	def mark_soft_dirty(self) -> None:
		"""標記微幅計數變動（如敲鍵盤次數），每 60 秒才合併存檔一次以減輕硬碟負擔。"""
		self._soft_dirty = True

	def get_recommended_tick_interval(self) -> float:
		"""有排隊事件或正在倒數搗蛋時維持 0.25 秒敏捷反應，平時放寬到 0.60 秒省下 CPU 搶佔。"""
		if not self._event_queue.empty() or self.chaos.pending_mischief is not None:
			return 0.25
		if self._sleep_purr_end_ts is not None or self._lounge_together_end_ts is not None:
			return 0.40
		return 0.60

	def _enqueue_bounded(self, item: Tuple[object, ...]) -> None:
		"""微秒級投遞事件到有界佇列；若瞬間滿載則先捨棄最舊一筆再放入，絕不阻塞也不爆記憶體。"""
		try:
			self._event_queue.put_nowait(item)
		except queue.Full:
			try:
				self._event_queue.get_nowait()
			except queue.Empty:
				pass
			try:
				self._event_queue.put_nowait(item)
			except queue.Full:
				pass

	def _log_event(self, category: str, event: str, summary: str = "", /, **fields: object) -> None:
		"""將任何貓咪與系統事件安全寫入專屬紀錄檔，自動附上目前貓咪名字方便多貓追蹤。"""
		try:
			if "cat" not in fields and getattr(self, "profile", None) is not None:
				fields["cat"] = self.profile.name
			self.event_logger.log(category, event, summary, **fields)
		except Exception:
			pass

	def _on_rate_breaker_trip(self, channel: str, cooldown_sec: float) -> None:
		"""當外部事件通道瞬間暴衝觸發熔斷時，同時記錄到專屬事件檔與 NVDA 除錯警告（不洗版）。"""
		self._log_event(
			"BREAKER",
			"rate_breaker_trip",
			f"外部事件通道 {channel} 瞬間暴衝，啟動熔斷保護",
			channel=channel,
			cooldown_sec=cooldown_sec,
		)
		if logHandler is None:
			return
		try:
			logHandler.log.debugWarning(f"nvdaCat rate breaker tripped: channel={channel} cooldown={cooldown_sec:.0f}s")
		except Exception:
			pass

	def _is_meeting_muted(self) -> bool:
		"""判斷現在是否正處於線上會議、通話或錄音的自動靜音保護中。"""
		return bool(self.profile.preferences.meeting_auto_mute and self.context.meeting_quiet)

	def _is_newbie_grace_active(self, now_ts: Optional[float] = None) -> bool:
		"""剛領養前 24 小時（預設日常陪伴場景）放慢背景主動打擾頻率，讓新手無壓力上手。"""
		adopted_ts = float(getattr(self.profile, "adopted_timestamp", 0.0) or 0.0)
		if adopted_ts <= 0.0:
			return False
		now = self.clock() if now_ts is None else now_ts
		return 0.0 <= (now - adopted_ts) < 86400.0 and self.profile.preferences.companion_preset == "daily_cozy"

	def enqueue_raw_key(self, vk_code: int, pressed: bool) -> None:
		"""無鎖且不耗時地把按鍵事件放進佇列，並透過速率熔斷防止異常連發。"""
		if pressed:
			if not self.rate_breaker.allow("key"):
				return
			self._enqueue_bounded(("key", vk_code, True))

	def enqueue_foreground_change(self, app_name: str, window_title: str = "", window_class: str = "") -> None:
		"""無鎖且不耗時地把視窗切換與類別放進佇列，立刻把控制權還給 NVDA。"""
		if not self.rate_breaker.allow("fg"):
			return
		self._enqueue_bounded(("fg", app_name, window_title, window_class))

	def enqueue_focus_change(self, is_protected: bool) -> None:
		"""無鎖且不耗時地把焦點是否為密碼欄位放進佇列，保護密碼輸入安全。"""
		if not self.rate_breaker.allow("focus"):
			return
		self._enqueue_bounded(("focus", bool(is_protected)))

	def enqueue_system_notification(
		self,
		source: str = "",
		text: str = "",
		app_name: str = "",
		window_class: str = "",
	) -> None:
		"""無鎖且不耗時地把系統通知事件放進佇列，並受速率熔斷保護絕不洗爆佇列。"""
		if not self.rate_breaker.allow("notify"):
			return
		self._enqueue_bounded(("notify", source, text, app_name, window_class))

	def drain_pending_events(self, max_items: int = 64) -> int:
		"""由背景執行緒批次消化排隊事件，同批多筆視窗切換只保留最後一筆避免重複觸發。"""
		items: List[Tuple[object, ...]] = []
		while len(items) < max_items:
			try:
				items.append(self._event_queue.get_nowait())
			except queue.Empty:
				break
		if not items:
			return 0

		last_fg_idx = -1
		for idx, item in enumerate(items):
			if item[0] == "fg":
				last_fg_idx = idx

		for idx, item in enumerate(items):
			kind = item[0]
			if kind == "key":
				self.handle_raw_key(int(item[1]), bool(item[2]))
			elif kind == "fg":
				if idx != last_fg_idx:
					continue
				win_cls = str(item[3]) if len(item) > 3 else ""
				self.handle_foreground_change(str(item[1]), str(item[2]), win_cls)
			elif kind == "focus":
				self.handle_focus_change(bool(item[1]))
			elif kind == "notify":
				notify_app = str(item[3]) if len(item) > 3 else ""
				notify_cls = str(item[4]) if len(item) > 4 else ""
				self.handle_system_notification(
					str(item[1]),
					str(item[2]),
					app_name=notify_app,
					window_class=notify_cls,
				)
		return len(items)

	def _load_or_init(self) -> Tuple[CatProfile, Optional[PersonalityState], Optional[RoomWorldState], Optional[Dict[str, object]], Optional[EconomyState]]:
		"""啟動時從 JSON 讀取舊貓咪、房間世界與經濟進度；遇 v1 舊存檔會先備份再安全升級。"""
		saved = self.storage.load()
		if saved and isinstance(saved.get("profile"), dict):
			migrated, did_migrate = migrate_payload(saved, backup_fn=self.storage.backup_file)
			self._migrated_on_load = did_migrate
			try:
				raw_ver = migrated.get("schema_version")
				if raw_ver is None:
					raw_ver = migrated.get("version", CURRENT_SCHEMA_VERSION)
				self._loaded_schema_version = max(CURRENT_SCHEMA_VERSION, int(raw_ver))
			except (TypeError, ValueError):
				self._loaded_schema_version = CURRENT_SCHEMA_VERSION

			known_top = {"version", "schema_version", "profile", "state", "world", "brain", "economy"}
			self._extra_top_fields = {
				str(k): v for k, v in migrated.items()
				if str(k) not in known_top
			}

			profile = CatProfile.from_dict(migrated["profile"])
			state_raw = migrated.get("state")
			state = (
				PersonalityState.from_dict(state_raw, profile)
				if isinstance(state_raw, dict)
				else None
			)
			world_raw = migrated.get("world")
			world = (
				RoomWorldState.from_dict(world_raw)
				if isinstance(world_raw, dict)
				else None
			)
			brain_raw = migrated.get("brain")
			brain_dict = brain_raw if isinstance(brain_raw, dict) else None
			econ_raw = migrated.get("economy")
			econ_state = (
				EconomyState.from_dict(econ_raw)
				if isinstance(econ_raw, dict)
				else EconomyState()
			)
			self.needs_adoption = False
			return profile, state, world, brain_dict, econ_state

		self.needs_adoption = True
		temp_profile = draw_random_cat(_("小橘"), rng=self.rng, adopted_timestamp=self.clock())
		return temp_profile, None, None, None, EconomyState()

	def _speak(self, text: Optional[str], force: bool = False, urgent: bool = False) -> None:
		"""依照玩家是否開啟旁白決定要不要唸出提示；無論是否唸出都會記進專屬紀錄。"""
		if not text:
			return
		if force or self.profile.preferences.narration_enabled:
			self._log_event("SPEECH", "speak", text, force=force, urgent=urgent)
			self.speak_callback(text, urgent)
		else:
			self._log_event("SPEECH", "speak_suppressed", text, reason="narration_disabled")

	def _speak_ambient(self, text: Optional[str]) -> None:
		"""背景自主生活預設走純聲音演戲，若開啟完整旁白則唸出，無論如何都把劇情寫入專屬紀錄。"""
		if not text:
			return
		self.world.state.last_cat_action_summary = text
		if (
			self.profile.preferences.narration_enabled
			and self.profile.preferences.ambient_narration_mode == "full_story"
		):
			self._log_event("SPEECH", "speak", text, ambient=True)
			self.speak_callback(text, False)
		else:
			self._log_event("SPEECH", "speak_suppressed", text, reason="ambient_sound_first")

	def _is_cat_audible(self, priority: str = "normal") -> bool:
		"""判斷貓咪的聲音此刻是否聽得見：外出遊蕩不在家時絕無貓聲；異房時只允許重大事件穿透。"""
		if self.life.is_wandering_out(self.clock()):
			return False
		if priority == "critical":
			return True
		if not self.profile.preferences.room_isolation_enabled:
			return True
		return self.world.is_same_room()

	def _summon_cat_into_user_room_if_away(self, now: float, cue: str = "door_scratch") -> bool:
		"""當人在次要房間主動呼叫或搖零食袋時，讓貓從桌面主房間推門進來找你。"""
		if self.world.is_same_room():
			return False
		target_room = self.world.state.user_room_id
		self.audio.play(
			cue,
			position=(0.0, -2.0),
			voice_pitch=self.profile.effective_voice_pitch,
			acoustic_env="behind_door",
		)
		self.world.move_cat_to_room(target_room, now, stay_sec=360.0)
		return True

	def set_visual_callbacks(
		self,
		on_visual: Optional[Callable[..., None]] = None,
		on_config: Optional[Callable[[str, str, bool], None]] = None,
	) -> None:
		"""註冊弱視友善浮動小貓的畫面更新與設定變更回呼。"""
		self._visual_callback = on_visual
		self._visual_config_callback = on_config

	def notify_visual(
		self,
		cue: str = "",
		event: str = "",
		room_x: Optional[float] = None,
	) -> None:
		"""將音效或事件非阻塞地對應到高對比插畫並通知浮動視窗（未啟用時零成本）。"""
		cb = self._visual_callback
		if cb is None:
			return
		try:
			now = self.clock()
			is_away = self.life.is_wandering_out(now)
			if is_away:
				spec = resolve_visual_for_event("away_wandering", is_away=True)
			elif event:
				spec = resolve_visual_for_event(event, is_away=False)
				if spec.sprite_id == "idle_sit" and cue:
					spec = resolve_visual_for_cue(cue, is_away=False)
			elif cue:
				spec = resolve_visual_for_cue(cue, is_away=False)
			else:
				spec = resolve_visual_for_event("", is_away=False)
			pos_x = self.personality.state.room_x if room_x is None else float(room_x)
			cb(
				spec.sprite_id,
				spec.label,
				room_x=pos_x,
				hold_sec=spec.hold_sec,
				is_away=is_away,
				is_sleeping=(self.personality.get_activity_mode(now) == "sleeping"),
				seat_stolen=self.life.seat_stolen,
			)
		except Exception:
			pass

	def _play_outcome_audio(
		self,
		result: Dict[str, object],
		urgent: bool = False,
		passive: bool = False,
		source: str = "",
	) -> None:
		"""播放事件結果裡的主音效與後續音效，並依所在房間位置套用悶音或空間殘響。"""
		pitch = self.profile.effective_voice_pitch
		pos = result.get("pos", (0.0, 0.6))
		start_pos = result.get("start_pos")
		acoustic_env = str(
			result.get("acoustic_env")
			or SPOT_ACOUSTICS.get(self.personality.state.current_spot, "intimate")
		)
		cue = result.get("cue")
		if isinstance(cue, str):
			px = float(pos[0]) if isinstance(pos, (tuple, list)) and len(pos) >= 1 else None
			self.notify_visual(cue=cue, event=str(result.get("outcome") or result.get("event") or ""), room_x=px)
			if start_pos is not None and start_pos != pos:
				self.audio.play_moving(
					cue,
					start_pos,
					pos,
					voice_pitch=pitch,
					urgent=urgent,
					acoustic_env=acoustic_env,
					source=source,
				)  # type: ignore[arg-type]
			else:
				self.audio.play(
					cue,
					position=pos,
					voice_pitch=pitch,
					urgent=urgent,
					acoustic_env=acoustic_env,
					passive=passive and not urgent,
					source=source,
				)  # type: ignore[arg-type]

		followup = result.get("followup_cue")
		if followup is not None and isinstance(followup, str):
			followup_pos = result.get("followup_pos", pos)
			self.audio.play(
				followup,
				position=followup_pos,
				voice_pitch=pitch,
				urgent=False,
				acoustic_env=acoustic_env,
				passive=passive,
				source=f"{source}:followup" if source else "followup",
			)  # type: ignore[arg-type]

	def _play_accessory_accent(
		self,
		pos: Tuple[float, float],
		acoustic_env: str = "intimate",
	) -> None:
		"""依主人幫貓咪挑選的可愛配飾，在走動或打招呼後點綴專屬聲音（絲絨蝴蝶結則安靜無聲）。"""
		acc_id = self.profile.preferences.accessory
		spec = ACCESSORY_CATALOG.get(acc_id)
		if spec is None or spec[1] is None:
			return
		self.audio.play(
			spec[1],
			position=pos,
			voice_pitch=1.0,
			acoustic_env=acoustic_env,
			gain_scale=0.35,
		)

	def adopt_cat(self, name: str) -> Dict[str, object]:
		"""幫新領養的貓咪取名並抽出品種、聲線與小習慣，然後立刻存檔。"""
		with self._lock:
			now = self.clock()
			self.profile = draw_random_cat(name, rng=self.rng, adopted_timestamp=now)
			self.personality = PersonalityEngine(
				profile=self.profile,
				state=None,
				rng=self.rng,
				clock=self.clock,
				hour_provider=self.personality.hour_provider,
				date_provider=self.personality.date_provider,
			)
			self.world = WorldEngine(rng=self.rng, clock=self.clock)
			self.brain = CatBrain(rng=self.rng, clock=self.clock, profile=self.profile)
			self.economy = EconomyEngine(EconomyState(last_companion_ts=now))
			self.life = LifeFeaturesState()
			arrival_note = self.life.new_home.start_if_new(
				tsundere=self.profile.initial_tsundere / 100.0,
				playful=self.profile.initial_playful / 100.0,
				clingy=self.profile.initial_clingy / 100.0,
			)
			self.audio.set_room_scale(self.economy.get_room_acoustic_scale())
			self.world.update_environment(
				self.personality.hour_provider(),
				self.personality.get_effective_weather(self.profile.preferences.weather_mode),
				now,
				water_decay_factor=self.economy.get_facility_decay_factor("water"),
				unlocked_zones=self.economy.state.unlocked_zones,
			)
			self.needs_adoption = False
			self.personality.record_milestone("adopted")
			self._cat_roster = [{
				"profile": self.profile,
				"personality": self.personality,
				"brain": self.brain,
				"life": self.life,
			}]
			self._active_cat_index = 0
			self.save_state()

			self.audio.play("meow_happy", position=(0.0, 0.5), voice_pitch=self.profile.effective_voice_pitch, urgent=True)
			signature = self.personality.get_personality_signature()
			intro = _(
				"領養成功！{name}是一隻{breed}，聲音是{voice}，小習慣是{habit}，性格特徵是{signature}。{arrival}"
			).format(
				name=self.profile.name,
				breed=self.profile.breed.display_name,
				voice=self.profile.voice.display_name,
				habit=self.profile.quirky_habit,
				signature=signature,
				arrival=arrival_note,
			)
			self._speak(intro, force=True)
			self._log_event(
				"INTERACT",
				"adopt_cat",
				f"領養新貓咪：{self.profile.name}",
				breed=self.profile.breed_id,
				voice=self.profile.voice_id,
				habit=self.profile.habit_id,
			)
			return {
				"name": self.profile.name,
				"breed": self.profile.breed.display_name,
				"voice": self.profile.voice.display_name,
				"habit": self.profile.quirky_habit,
				"personality_signature": signature,
				"favorite_spot": self.profile.favorite_spot,
				"narration": intro,
			}

	def call_cat(self) -> Dict[str, object]:
		"""呼叫貓咪（NVDA+Alt+C）：看傲嬌度決定過來還是只回一聲，並反應是否剛被吵醒。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("{name}還在專注模式角落睡覺，按專注鍵可以叫醒牠。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}

			now = self.clock()
			if self.life.is_wandering_out(now):
				remain = max(1, int(round((self.life.wander_until_ts - now) / 60.0)))
				msg = _("你喊了{name}一聲，但家裡安安靜靜的沒有回應——牠正在外面「{dest}」附近遊蕩，約 {min} 分鐘後才回來。").format(
					name=self.profile.name,
					dest=self.life.wander_destination or _("附近街角"),
					min=remain,
				)
				self._speak(msg, force=True)
				return {"outcome": "away_wandering", "narration": msg}
			summoned = self._summon_cat_into_user_room_if_away(now, cue="door_scratch")
			brain_fb = self.brain.on_user_interaction("call", self.personality.hour_provider(), now)
			result = self.personality.handle_call(now)
			if summoned and result.get("outcome") == "come_over" and isinstance(result.get("narration"), str):
				result["narration"] = _("聽到你在隔壁叫牠，牠立刻推開門跑過來了！{text}").format(text=result["narration"])
			if brain_fb.get("wakeup_groggy"):
				self.audio.play(
					"stretch_yawn",
					position=(self.personality.state.room_x, self.personality.state.room_y),
					voice_pitch=self.profile.effective_voice_pitch,
				)
			elif brain_fb.get("distracted"):
				self.audio.play(
					"chirp_ekekek",
					position=(self.personality.state.room_x, self.personality.state.room_y),
					voice_pitch=self.profile.effective_voice_pitch,
					gain_scale=0.55,
				)
			flavor = str(brain_fb.get("flavor_note") or "")
			if flavor and isinstance(result.get("narration"), str):
				result["narration"] = f"{result['narration']}（{flavor}）"
			if brain_fb.get("interrupted_intent"):
				result["interrupted_intent"] = brain_fb["interrupted_intent"]
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.save_state()
			self._log_event(
				"INTERACT",
				"call_cat",
				f"呼叫貓咪結果：{result.get('outcome')}",
				outcome=result.get("outcome"),
				cue=result.get("cue"),
				summoned=summoned,
			)
			return result

	def shake_treat_bag(self) -> Dict[str, object]:
		"""搖零食袋（NVDA+Alt+T）：沒吃太飽就會衝過來，吃太飽會拒絕。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，{name}乖乖忍住沒有衝過來。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}

			now = self.clock()
			if self.life.is_wandering_out(now):
				msg = _("你搖了搖零食袋，但{name}正在外面遊蕩不在家，等牠回來再請牠吃吧！").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "away_wandering", "narration": msg}
			summoned = False
			if self.personality.state.satiety < self.personality.get_treat_refusal_threshold():
				summoned = self._summon_cat_into_user_room_if_away(now, cue="treat_bag")
			self.brain.on_user_interaction("treat", self.personality.hour_provider(), now)
			result = self.personality.handle_treat_bag(now)
			if summoned and result.get("outcome") == "dash_treat" and isinstance(result.get("narration"), str):
				result["narration"] = _("隔著門聽見零食袋聲，牠一路推門衝進這個視窗！{text}").format(text=result["narration"])
			if self.life.seat_stolen and result.get("outcome") != "too_full":
				self.life.seat_stolen = False
				result["narration"] = str(result.get("narration") or "") + _(" 零食香成功把牠拐下椅子，座位還給你囉！")
			trust_note = self.life.new_home.build_trust(15)
			if trust_note:
				result["narration"] = str(result.get("narration") or "") + f" {trust_note}"
			if result.get("outcome") != "too_full":
				self.brain.observe_stimulus("treat", now_ts=now)
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.save_state()
			self._log_event(
				"INTERACT",
				"shake_treat_bag",
				f"搖零食袋結果：{result.get('outcome')}",
				outcome=result.get("outcome"),
				cue=result.get("cue"),
				satiety=self.personality.state.satiety,
			)
			return result

	def pet_cat(self, zone: Optional[str] = None) -> Dict[str, object]:
		"""摸貓咪（NVDA+Alt+P）：依目前部位與短期戒心給予回饋，摸太多次一樣會隨機翻臉。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，讓{name}安靜休息一下吧。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}

			target_zone = zone or self.profile.preferences.selected_pet_zone
			now = self.clock()
			brain_fb = self.brain.on_user_interaction(
				f"pet_{target_zone}",
				self.personality.hour_provider(),
				now,
			)
			# 若貓咪還留著剛才被嚇到或被抓包的「戒心餘韻」，直接摸頭或摸背會先甩尾閃避一下
			if (
				brain_fb.get("wary_guard")
				and not self.personality.state.hiding
				and not self.personality.is_catnip_active(now)
			):
				self.brain.observe_stimulus("affection", intensity=0.55, now_ts=now)
				pos = (self.personality.state.room_x, self.personality.state.room_y)
				guard_res: Dict[str, object] = {
					"outcome": "wary_guard",
					"cue": "tail_thump",
					"pos": pos,
					"narration": _("{name}還記得剛才有點戒心，甩了兩下尾巴閃開一點；先摸下巴或拿零食哄牠吧。").format(
						name=self.profile.name,
					),
				}
				self._play_outcome_audio(guard_res, urgent=True)
				self._speak(str(guard_res["narration"]))
				self.mark_dirty()
				return guard_res

			result = self.personality.handle_pet(zone=target_zone, now_ts=now)
			outcome = str(result.get("outcome") or "")
			if outcome in ("belly_kick", "bite_escape"):
				self.brain.observe_stimulus("belly_trap" if outcome == "belly_kick" else "bite_warning", now_ts=now)
			elif outcome == "warning":
				self.brain.observe_stimulus("startle", intensity=0.4, now_ts=now)
			elif outcome not in ("blocked_by_focus", "hiding_progress", "belly_limit"):
				self.brain.observe_stimulus("chin_pet" if target_zone == "chin" else "affection", now_ts=now)

			if outcome not in ("bite_warning", "blocked_by_focus", "hiding_progress", "belly_trap", "belly_kick", "bite_escape"):
				fur_note = self.world.get_fur_sensation_note(now)
				if fur_note and isinstance(result.get("narration"), str):
					result["narration"] = f"{result['narration']}{fur_note}"
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.save_state()
			self._log_event(
				"INTERACT",
				"pet_cat",
				f"摸貓（{target_zone}）：{outcome}",
				zone=target_zone,
				outcome=outcome,
				cue=result.get("cue"),
			)
			return result

	def feed_meal(self) -> Dict[str, object]:
		"""餵貓咪吃正餐（NVDA+Alt+F）：就算剛才在角落也能聽出牠跑去吃飯喝水。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，先解除專注再放飯吧。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}

			now = self.clock()
			if self.life.is_wandering_out(now):
				self.world.on_feed_meal()
				msg = _("你先把飯碗補滿乾乾，等{name}遊蕩回家就有飯吃囉！").format(name=self.profile.name)
				self._speak(msg, force=True)
				self.save_state()
				return {"outcome": "away_wandering", "narration": msg}
			self.brain.on_user_interaction("feed_meal", self.personality.hour_provider(), now)
			self.brain.observe_stimulus("feed", now_ts=now)
			result = self.personality.handle_feed_meal(now)
			self.world.on_feed_meal()
			if result.get("outcome") in ("ate_meal", "recovered"):
				coins_gained = self.economy.reward_daily_care("feed", self.personality.date_provider(), 4)
				if coins_gained > 0:
					result["coins_gained"] = coins_gained
					result["narration"] = str(result.get("narration") or "") + _(
						"（今日首次餵飯 +{coins} 金幣）"
					).format(coins=coins_gained)
			trust_note = self.life.new_home.build_trust(18)
			if trust_note:
				result["narration"] = str(result.get("narration") or "") + f" {trust_note}"
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.save_state()
			self._log_event(
				"INTERACT",
				"feed_meal",
				f"餵正餐：{result.get('outcome')}",
				outcome=result.get("outcome"),
				satiety=self.personality.state.satiety,
			)
			return result

	def care_routine(self) -> Dict[str, object]:
		"""照顧貓咪（NVDA+Alt+G）：貓砂髒了會先清砂，乾淨時幫牠舒服梳毛。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，讓{name}安靜睡一下再照顧牠吧。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}

			result = self.personality.handle_care_routine(self.clock())
			if result.get("outcome") in ("cleaned_litter", "brushed_fur"):
				coins_gained = self.economy.reward_daily_care("care", self.personality.date_provider(), 4)
				if coins_gained > 0:
					result["coins_gained"] = coins_gained
					result["narration"] = str(result.get("narration") or "") + _(
						"（今日首次照顧 +{coins} 金幣）"
					).format(coins=coins_gained)
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.save_state()
			self._log_event(
				"INTERACT",
				"care_routine",
				f"日常照顧：{result.get('outcome')}",
				outcome=result.get("outcome"),
				litter=self.personality.state.litter_cleanliness,
			)
			return result

	def _cycle_pref_option(
		self,
		attr: str,
		options: Sequence[str],
		labels: Dict[str, str],
		msg_fmt: str,
		default_idx: int = 0,
		on_after: Optional[Callable[[str], None]] = None,
	) -> str:
		"""共用偏好輪切輔助函式：安全切換下一個選項、存檔、執行回呼並報讀最新設定。"""
		with self._lock:
			prefs = self.profile.preferences
			cur = str(getattr(prefs, attr, ""))
			idx = options.index(cur) if cur in options else default_idx
			next_val = options[(idx + 1) % len(options)]
			setattr(prefs, attr, next_val)
			if on_after is not None:
				on_after(next_val)
			self.save_state()
			self._speak(msg_fmt.format(label=labels.get(next_val, next_val)), force=True)
			return next_val

	def cycle_pet_zone(self) -> str:
		"""循環切換摸貓部位（NVDA+Alt+B）：頭頂 → 下巴 → 背上 → 肚子。"""
		return self._cycle_pref_option(
			"selected_pet_zone",
			PET_ZONES,
			PET_ZONE_LABELS,
			_("摸貓部位已切到：{label}。"),
		)

	def cycle_presence_level(self) -> str:
		"""切換存在感三檔（NVDA+Alt+V）：黏人高存在感 → 自然適中 → 低調安靜。"""
		def _refresh_timers(next_level: str) -> None:
			now = self.clock()
			self._next_ambient_ts = now + self.personality.compute_next_ambient_delay_sec(
				self.context.is_user_actively_typing(now),
				presence_level=next_level,
			)
			self._next_brain_arc_ts = now + self._compute_next_brain_delay()

		return self._cycle_pref_option(
			"presence_level",
			PRESENCE_LEVELS,
			PRESENCE_LABELS,
			_("存在感模式已切到：{label}。"),
			default_idx=1,
			on_after=_refresh_timers,
		)

	def check_welcome_home(self, away_seconds: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""檢查離開時間並觸發回家迎接，讓玩家每次回到電腦旁都能感受到貓咪在等你。"""
		with self._lock:
			if self.life.is_wandering_out(self.clock()):
				return None
			gap = self._startup_away_seconds if away_seconds is None else away_seconds
			self._startup_away_seconds = 0.0
			if gap < 900.0:
				return None
			story = self.chaos.pick_offline_story(self.profile.name)
			result = self.personality.evaluate_welcome_home(gap, story, self.clock())
			if result is None:
				return None
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""), force=True)
			if result.get("long_absence"):
				# 離開超過 4 小時才回來，貓咪有高機率順便叼禮物給你當重逢驚喜
				self.trigger_gift_event()
			self.save_state()
			return result

	def toggle_focus_mode(self) -> Dict[str, object]:
		"""切換專注模式（NVDA+Alt+Q）：開啟安靜守護，解除時會看冷落多久決定抱怨程度。"""
		with self._lock:
			now = self.clock()
			if not self.personality.state.focus_mode:
				self.brain.on_user_interaction("focus_on", self.personality.hour_provider(), now)
				result = self.personality.enter_focus_mode(now)
				self.chaos.pending_mischief = None
				self.audio.stop_all()
			else:
				result = self.personality.exit_focus_mode(now)
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""), force=True)
			self.save_state()
			return result

	def toggle_narration(self) -> bool:
		"""切換「音效+短旁白」或「純真實音效」雙模式（NVDA+Alt+N）。"""
		with self._lock:
			enabled = not self.profile.preferences.narration_enabled
			self.profile.preferences.narration_enabled = enabled
			self.save_state()
			if enabled:
				self._speak(_("已開啟簡短旁白與真實音效雙軌模式。"), force=True)
			else:
				self._speak(_("已切換為純真實音效模式，只有查詢狀態才會說話。"), force=True)
			return enabled

	def shout_stop(self) -> Dict[str, object]:
		"""大喊一聲「不行！」（NVDA+Alt+X），在 1.5 秒前兆內阻止貓咪搗蛋，並讓貓學乖。"""
		with self._lock:
			now = self.clock()
			result = self.chaos.shout_stop(
				self.profile.name,
				now,
				boldness=self.profile.boldness,
				clingy=self.personality.state.clingy,
			)
			if result.get("outcome") == "stopped_mischief":
				self.brain.on_user_interaction("shout_stop", self.personality.hour_provider(), now)
				self.brain.observe_stimulus("shout_stop", now_ts=now)
				self.personality.record_diary("mischief_stopped", 1)
				self.mark_dirty()
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""), urgent=True)
			return result

	def query_status(self) -> str:
		"""主動播報貓咪目前的位置、陪伴天數、心情、親密度、照顧與禮物進度（NVDA+Alt+S）。"""
		with self._lock:
			self.personality.update_time_decay(self.clock())
			self.personality.touch_companionship_day()
			s = self.personality.state
			level, level_title = self.personality.get_affinity_level()
			archetype = self.personality.get_personality_archetype()
			phase_label = self.personality.get_circadian_label()
			spot_label = self.personality.get_current_spot_label()
			presence_label = PRESENCE_LABELS.get(self.profile.preferences.presence_level, _("自然適中"))
			zone_label = PET_ZONE_LABELS.get(self.profile.preferences.selected_pet_zone, _("頭頂"))
			gift_count = len(s.collected_gifts)
			total_gifts = len(GIFT_CATALOG)
			unlock_count = len(s.unlocked_items)

			status_line = _(
				"{name}，{breed}，陪你第{days}天，現在在{spot}（{phase}）。"
				"個性{archetype}，{signature}，小習慣是{habit}，心情{mood}，飽足{satiety}，貓砂整潔{litter}，親密度第{level}級（{level_title}）。"
				"存在感{presence}，摸貓部位{zone}。禮物{gifts}／{total}，已解鎖{unlocks}項。"
			).format(
				name=self.profile.name,
				breed=self.profile.breed.display_name,
				days=s.companionship_days,
				spot=spot_label,
				phase=phase_label,
				archetype=archetype,
				signature=self.personality.get_personality_signature(),
				habit=self.profile.quirky_habit,
				mood=s.mood,
				satiety=s.satiety,
				litter=s.litter_cleanliness,
				level=level,
				level_title=level_title,
				presence=presence_label,
				zone=zone_label,
				gifts=gift_count,
				total=total_gifts,
				unlocks=unlock_count,
			)
			if s.hiding:
				status_line += _("牠正躲在角落生悶氣，快哄哄牠。")
			elif s.focus_mode:
				status_line += _("目前在專注模式安靜休息中。")
			self._speak(status_line, force=True)
			return status_line

	def handle_focus_change(self, is_protected: bool) -> None:
		"""更新焦點保護狀態：一旦進出密碼欄位才記一筆，並立即停用任何鍵盤搗蛋。"""
		with self._lock:
			prev = self.context.is_protected_focus
			self.context.on_focus_change(is_protected)
			if prev != self.context.is_protected_focus:
				self._log_event(
					"CONTEXT",
					"focus_protected",
					"進入密碼欄位（停用搗蛋）" if self.context.is_protected_focus else "離開密碼欄位",
					protected=self.context.is_protected_focus,
				)

	def handle_system_notification(
		self,
		source: str = "",
		text: str = "",
		app_name: str = "",
		window_class: str = "",
	) -> Optional[Dict[str, object]]:
		"""處理 Windows 系統通知或提示：濾除終端機等雜訊後，僅在同房可聽見時張望並記下原因。"""
		with self._lock:
			if self.personality.state.focus_mode:
				self._log_event("NOTIFY", "notification_blocked", "專注模式中略過通知", reason="focus_mode", source=source)
				return None
			if self.context.media_quiet:
				self._log_event("NOTIFY", "notification_blocked", "影音播放中略過通知", reason="media_quiet", source=source)
				return None
			if self._is_meeting_muted():
				self._log_event("NOTIFY", "notification_blocked", "會議／通話靜音中略過通知", reason="meeting_muted", source=source)
				return None
			if self.personality.state.hiding:
				self._log_event("NOTIFY", "notification_blocked", "貓咪躲藏中略過通知", reason="hiding", source=source)
				return None
			if self.context.is_user_reading():
				self._log_event("NOTIFY", "notification_blocked", "長文伴讀中略過通知", reason="reading", source=source)
				return None
			if is_noisy_system_notification(source, text, app_name=app_name, window_class=window_class):
				self.event_logger.record_filtered_noise(
					"noisy_notify",
					category="NOTIFY",
					summary="已過濾終端機或高頻雜訊通知",
					source=source,
					app=app_name,
					cls=window_class,
				)
				return None
			event = self.context.on_system_notification(
				source,
				text,
				app_name=app_name,
				window_class=window_class,
			)
			if event is None:
				self._log_event(
					"NOTIFY",
					"notification_cooldown",
					"系統通知仍在 45 秒冷卻中",
					source=source,
					app=app_name,
				)
				return None
			audible = self._is_cat_audible("normal")
			if audible:
				pos = (self.personality.state.room_x, self.personality.state.room_y)
				env = SPOT_ACOUSTICS.get(self.personality.state.current_spot, "intimate")
				self.brain.observe_stimulus("notification", now_ts=self.clock())
				sound_kind = classify_system_sound_event(source, text, app_name=app_name)
				if sound_kind == "error":
					self.audio.play(
						"startled_run",
						position=pos,
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env=env,
						passive=True,
						source="system_notification",
					)
				else:
					self.audio.play(
						"ear_twitch",
						position=pos,
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env=env,
						passive=True,
						source="system_notification",
					)
			self._log_event(
				"NOTIFY",
				"system_notification",
				f"收到系統通知：{event['source'] or 'system'}",
				source=event["source"],
				text=event["text"],
				app=app_name,
				audible=audible,
				cue="meow_curious" if audible else "",
			)
			return {"event": "system_notification", "cue": "meow_curious", "source": event["source"]}

	def handle_foreground_change(
		self,
		app_name: str,
		window_title: str = "",
		window_class: str = "",
	) -> Optional[Dict[str, object]]:
		"""處理視窗切換：區分桌面主房間與次要視窗房間，並完整記錄切房與會議靜音轉換。"""
		with self._lock:
			prev_meeting_muted = self._is_meeting_muted()
			event = self.context.on_foreground_change(app_name, window_title, window_class=window_class)
			if event is None:
				# 即使處於 8 秒切換冷卻期間，仍須同步最新房間 ID 與會議靜音保護
				cur_room = self.context.current_room_id
				room_changed = cur_room != self.world.state.user_room_id
				if room_changed:
					self.world.set_user_room(cur_room)
					if cur_room != "desktop_home":
						self._next_visit_check_ts = max(
							self._next_visit_check_ts,
							self.clock() + self.rng.uniform(45.0, 90.0),
						)
				now_meeting_muted = self._is_meeting_muted()
				if now_meeting_muted:
					self.audio.stop_all()
					if not prev_meeting_muted or room_changed:
						self._log_event(
							"CONTEXT",
							"meeting_mute_active",
							"偵測到會議／通話／錄音視窗，進入自動靜音",
							app=app_name,
							room=cur_room,
						)
				elif prev_meeting_muted:
					self._log_event("CONTEXT", "meeting_mute_ended", "離開會議／通話視窗，解除自動靜音", app=app_name, room=cur_room)
				elif room_changed:
					if cur_room != "desktop_home" and not self._is_cat_audible("normal"):
						self.audio.stop_ambient()
					self._log_event("CONTEXT", "room_sync_cooldown", "切窗冷卻期間同步所在房間", app=app_name, room=cur_room)
				return None

			category = event["category"]
			new_room = event.get("room_id", "desktop_home")
			prev_room = self.world.state.user_room_id
			self.world.set_user_room(new_room)
			if prev_room != new_room and new_room != "desktop_home":
				self._next_visit_check_ts = max(
					self._next_visit_check_ts,
					self.clock() + self.rng.uniform(45.0, 90.0),
				)
			if self._is_meeting_muted():
				self.audio.stop_all()
				self._log_event(
					"CONTEXT",
					"meeting_mute_active",
					"切換到會議／通話／錄音視窗，已靜音全部音效",
					app=app_name,
					prev_room=prev_room,
					new_room=new_room,
				)
				return None
			if prev_meeting_muted:
				self._log_event("CONTEXT", "meeting_mute_ended", "已離開會議／通話視窗，恢復正常陪伴", app=app_name, room=new_room)
			if prev_room != new_room and not self._is_cat_audible("normal"):
				self.audio.stop_ambient()

			# 桌面主房間不當作檔案總管統計，也不把貓咪強制搬進紙箱
			if new_room == "desktop_home":
				if (
					self.personality.state.focus_mode
					or self.context.media_quiet
					or self.personality.state.hiding
				):
					self._log_event("CONTEXT", "enter_home_room_quiet", "回到桌面主房間（靜音或專注狀態）", prev_room=prev_room)
					return None

				now = self.clock()
				if self.life.is_wandering_out(now):
					# 貓咪外出遊蕩不在家，回到桌面絕對不可播放歡迎貓聲
					if "ceramic_water_fountain" in self.world.state.placed_decor.values():
						self.audio.play_ambient_bed(
							"fountain_water",
							position=ROOM_DECOR_SLOTS["back_left"][1],
							acoustic_env="room_reverb",
							gain_scale=0.34,
						)
					self._log_event(
						"CONTEXT",
						"enter_home_room_away",
						"回到桌面主房間（貓咪外出遊蕩中，保持安靜無貓聲）",
						prev_room=prev_room,
					)
					return None
				if prev_room != "desktop_home" and self.world.state.cat_room_id == "desktop_home":
					# 回到主房間聲景套用 25 秒冷卻，避免工作列／桌面或快速切窗反覆重播
					if (now - self._last_home_greet_ts) < 25.0:
						self.mark_dirty()
						self._log_event("CONTEXT", "home_greet_cooldown", "回到桌面主房間（25秒冷卻中不重複叫）", prev_room=prev_room)
						return None
					self._last_home_greet_ts = now
					spot = self.personality.state.current_spot
					pos = (self.personality.state.room_x, self.personality.state.room_y)
					acoustic_env = SPOT_ACOUSTICS.get(spot, "intimate")
					pitch = self.profile.effective_voice_pitch
					mode = self.personality.get_activity_mode(now)
					if "ceramic_water_fountain" in self.world.state.placed_decor.values():
						self.audio.play_ambient_bed(
							"fountain_water",
							position=ROOM_DECOR_SLOTS["back_left"][1],
							acoustic_env="room_reverb",
							gain_scale=0.34,
						)
					home_cue = "purr_soft" if mode == "sleeping" else "trill_greet"
					self.audio.play(
						home_cue,
						position=pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
						passive=True,
						source="enter_home_room",
					)
					self._speak_ambient(
						_("回到桌面主房間！{name}正在{spot}（{mode}）。").format(
							name=self.profile.name,
							spot=self.personality.get_current_spot_label(),
							mode=self.personality.get_activity_mode_label(now),
						)
					)
					self.mark_dirty()
					self._log_event(
						"CONTEXT",
						"enter_home_room",
						f"回到桌面主房間（{spot}/{mode}）",
						prev_room=prev_room,
						spot=spot,
						cue=home_cue,
					)
					return {
						"event": "app_switch",
						"category": "desktop",
						"room_id": new_room,
						"entered_home_room": True,
						"target_spot": spot,
						"acoustic_env": acoustic_env,
						"cue": home_cue,
					}

				self.mark_dirty()
				self._log_event("CONTEXT", "enter_home_room", "停留在桌面主房間", prev_room=prev_room)
				return None

			self.personality.record_habit_activity(category)
			target_spot = get_territory_for_category(category)
			self.world.state.last_app_territory = target_spot

			# 專注模式或正在看影片聽歌時，切換視窗不吵使用者
			if self.personality.state.focus_mode or self.context.media_quiet:
				return None

			if self.personality.state.hiding:
				return None

			now = self.clock()
			self.brain.observe_stimulus("app_switch", now_ts=now)
			weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
			self.world.on_cat_visited_spot(target_spot, weather, now)
			old_pos, new_pos = self.personality.move_to_spot(target_spot)
			acoustic_env = SPOT_ACOUSTICS.get(target_spot, "intimate")
			pitch = self.profile.effective_voice_pitch

			audible = self._is_cat_audible("normal")
			if audible and old_pos != new_pos:
				self.audio.play_moving(
					"paw_steps",
					old_pos,
					new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
				)
				self._play_accessory_accent(new_pos, acoustic_env)

			# 依軟體領地給予生活化的小反應與對應空間音色（異房時只記狀態不發聲）
			reaction_by_category = {
				"terminal": ("purr_soft", _("{name}跳到電腦散熱口暖風旁，盯著黑黑的終端機看。")),
				"editor": ("purr_soft", _("{name}乖乖窩在書桌左邊鍵盤旁聽你寫字。")),
				"browser": ("meow_curious", _("{name}跳上前方窗台邊，跟著新視窗看熱鬧。")),
				"files": ("cardboard_rustle", _("{name}鑽進資料夾紙箱裡好奇翻找起來。")),
				"chat": ("meow_curious", _("{name}跳上你腿邊聽聊天視窗，歪頭嗯了一聲。")),
			}
			cue, text_tpl = reaction_by_category.get(category, ("collar_bell", None))
			if audible:
				self.audio.play(
					cue,
					position=new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
					passive=True,
					source=f"app_switch:{category}",
				)
				if text_tpl:
					self._speak(text_tpl.format(name=self.profile.name))
			self.mark_dirty()
			self._log_event(
				"CONTEXT",
				"app_switch",
				f"切換視窗：{app_name or category}（{new_room}）",
				app=app_name,
				app_category=category,
				prev_room=prev_room,
				new_room=new_room,
				spot=target_spot,
				audible=audible,
				cue=cue if audible else "",
				media_quiet=self.context.media_quiet,
			)
			return {
				"event": "app_switch",
				"category": category,
				"room_id": new_room,
				"audible": audible,
				"target_spot": target_spot,
				"acoustic_env": acoustic_env,
				"cue": cue,
			}

	def handle_raw_key(self, vk_code: int, pressed: bool) -> Optional[Dict[str, object]]:
		"""處理底層按鍵感知：記錄今日打字次數、偵測離開迎接、深夜催睡、Delete 與快速打字。"""
		with self._lock:
			now = self.clock()
			if pressed:
				self.personality.record_diary("keystrokes", 1)
				self.economy.record_typing_key(
					vk_code,
					self.personality.date_provider(),
					is_non_typing=(vk_code in NON_TYPING_VK_CODES),
				)
				self.mark_soft_dirty()
			event = self.context.on_raw_key(vk_code, pressed)
			idle_return = self.context.pop_idle_return_seconds()
			if (
				idle_return is not None
				and not self.personality.state.focus_mode
				and not self.context.media_quiet
				and not self._is_meeting_muted()
			):
				welcome = self.check_welcome_home(away_seconds=idle_return)
				if welcome is not None:
					self._log_event("INTERACT", "idle_return", f"離座 {int(idle_return)} 秒後回來迎接", away_sec=int(idle_return))
					return {"event": "idle_return", **welcome}

			if (
				self.personality.state.focus_mode
				or self.context.media_quiet
				or self._is_meeting_muted()
				or self.personality.state.hiding
			):
				return None

			audible = self._is_cat_audible("normal")

			# 凌晨 0 到 4 點還在敲鍵盤時，每 45 分鐘輕聲催主人去睡覺（只在同房時出聲）
			current_hour = self.personality.hour_provider()
			if audible and pressed and 0 <= current_hour <= 4 and (now - self._last_late_night_nudge_ts) >= 2700.0:
				self._last_late_night_nudge_ts = now
				old_pos, lap_pos = self.personality.move_to_spot("lap")
				self.audio.play_moving("jump_desk", old_pos, lap_pos, voice_pitch=self.profile.effective_voice_pitch, source="late_night_nudge")
				self.audio.play("meow_lazy", position=lap_pos, voice_pitch=self.profile.effective_voice_pitch, passive=True, source="late_night_nudge")
				self._speak(_("很晚了喔！{name}跳到你腿上輕叫一聲，催你早點去睡覺。").format(name=self.profile.name))
				self._log_event("CONTEXT", "late_night_nudge", "深夜催主人去睡覺", hour=current_hour)
				return {"event": "late_night_nudge", "cue": "meow_lazy"}

			if event is None:
				return None

			if event["type"] == "reading_companion":
				if audible:
					pos = (self.personality.state.room_x, self.personality.state.room_y)
					self.audio.play_ambient_bed(
						"purr_soft",
						position=pos,
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env="intimate",
						gain_scale=0.38,
					)
					self._speak(_("你在專心讀長文，{name}安靜趴在一旁陪著你。").format(name=self.profile.name))
				self._log_event("CONTEXT", "reading_companion", "偵測到長文閱讀，進入安靜伴讀", audible=audible)
				return {"event": "reading_companion", "cue": "purr_soft", "audible": audible}

			if not audible:
				return None

			if event["type"] == "delete_key":
				self.personality.record_diary("deletes", 1)
				old_pos, trash_pos = self.personality.move_to_spot("desk_left")
				self.audio.play_moving("paw_dash", old_pos, trash_pos, voice_pitch=self.profile.effective_voice_pitch)
				self.audio.play("trash_rustle", position=trash_pos, voice_pitch=self.profile.effective_voice_pitch)
				if self.world.state.recycle_bin_count >= 5:
					self.audio.play("bag_roll", position=trash_pos, voice_pitch=self.profile.effective_voice_pitch)
					self._speak(
						_("資源回收筒裡塞了好多東西！{name}跳進去翻得沙沙響超起勁。").format(
							name=self.profile.name,
						)
					)
				else:
					self._speak(_("{name}跳進資源回收筒翻塑膠袋玩沙沙聲。").format(name=self.profile.name))
				self._log_event("CONTEXT", "delete_key", "按下 Delete 鍵，貓咪翻資源回收筒", recycle_count=self.world.state.recycle_bin_count)
				return {"event": "delete_key", "cue": "trash_rustle"}

			if event["type"] == "rapid_typing":
				old_pos, desk_pos = self.personality.move_to_spot("desk_right")
				self.audio.play_moving("paw_steps", old_pos, desk_pos, voice_pitch=self.profile.effective_voice_pitch, source="rapid_typing")
				self.audio.play("meow_curious", position=desk_pos, voice_pitch=self.profile.effective_voice_pitch, passive=True, source="rapid_typing")
				self._speak(_("你打字好快！{name}好奇湊過來看了一眼。").format(name=self.profile.name))
				self._log_event("CONTEXT", "rapid_typing", "偵測到快速打字，好奇湊近觀看")
				return {"event": "rapid_typing", "cue": "meow_curious"}

			if event["type"] == "paragraph_done":
				pos = (self.personality.state.room_x, self.personality.state.room_y)
				self.audio.play("meow_happy", position=pos, voice_pitch=self.profile.effective_voice_pitch, passive=True, source="paragraph_done")
				self.audio.play("collar_bell", position=pos, source="paragraph_done")
				self._speak(_("寫完一段囉！{name}搖著鈴鐺喵一聲幫你加油歡呼！").format(name=self.profile.name))
				self._log_event("CONTEXT", "paragraph_done", "打完一段按 Enter，貓咪啦啦隊歡呼")
				return {"event": "paragraph_done", "cue": "meow_happy"}
			return None

	def trigger_gift_event(self) -> Dict[str, object]:
		"""讓貓咪送上一份禮物並檢查解鎖（會依今天電腦活動軌跡挑選，就算播音樂也輕聲提示）。"""
		with self._lock:
			diary = self.personality.ensure_today_diary()
			gift = self.chaos.pick_contextual_gift(
				app_activity=diary.app_activity,
				delete_count=diary.deletes,
			)
			unlocked = self.personality.record_gift(gift.gift_id)
			pos = (0.2, 0.6) if self._is_cat_audible("normal") else (0.0, -2.0)
			env = "intimate" if self._is_cat_audible("normal") else "behind_door"
			self.audio.play("meow_happy", position=pos, voice_pitch=self.profile.effective_voice_pitch, acoustic_env=env)
			self.audio.play("gift_drop", position=pos, voice_pitch=self.profile.effective_voice_pitch, acoustic_env=env)

			if self._is_cat_audible("normal"):
				msg = _("{name}叼來禮物送你：{gift}。").format(name=self.profile.name, gift=gift.name)
			else:
				msg = _("{name}在主房間門外叼來禮物等你：{gift}。").format(name=self.profile.name, gift=gift.name)
			if unlocked:
				msg += _("還解鎖了新驚喜：{item}！").format(item="、".join(unlocked))
			# 送禮物屬於玩家定義的「重大事件」，就算在影音避讓或跨房隔音期間也要讓玩家知道
			self._speak(msg, urgent=False)
			self.save_state()
			return {"event": "gift_drop", "gift": gift.name, "unlocked": unlocked, "narration": msg}

	def trigger_mischief_event(self, kind: str = "cup_push") -> Optional[Dict[str, object]]:
		"""觸發有 1.5 秒喊停前兆的搗蛋事件（密碼欄與終端機下絕對安全停用）。"""
		with self._lock:
			if self.context.is_protected_focus:
				return None
			if kind == "keyboard_walk":
				if not self.profile.preferences.keyboard_mischief_enabled:
					return None
				if not self.context.is_mischief_safe():
					return None
			result = self.chaos.start_mischief(kind, self.clock())
			self._play_outcome_audio(result, urgent=True)
			# 搗蛋前兆是重大互動事件，讓玩家來得及按「不行！」
			self._speak(str(result.get("narration") or ""), urgent=True)
			return result

	def poll_system_sensors(self, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""在鎖外讀取 Windows 硬體與系統狀態，再進鎖同步世界並演出真實反應，絕不卡鍵盤。"""
		sensor_reader = self.system_sensors
		if sensor_reader is None:
			return None
		snap, events = sensor_reader.poll_events()
		with self._lock:
			now = self.clock() if now_ts is None else now_ts
			self.world.update_computer_world(snap.cpu_load_pct, snap.recycle_bin_items, now)

			if not events:
				return None
			if self.personality.state.focus_mode or self.personality.state.hiding:
				self._log_event("SENSOR", "sensor_skipped", f"略過系統感測事件 {events[0].get('type')}", reason="focus_or_hiding")
				return None

			ev = events[0]
			ev_type = str(ev["type"])
			if ev_type != "battery_low":
				if not self.rate_breaker.allow("sensor", now):
					self._log_event("SENSOR", "sensor_blocked", f"感測器熔斷略過 {ev_type}", reason="rate_breaker")
					return None
				if self._is_meeting_muted():
					self._log_event("SENSOR", "sensor_blocked", f"會議靜音略過 {ev_type}", reason="meeting_muted")
					return None
			pitch = self.profile.effective_voice_pitch
			audible = self._is_cat_audible("normal")

			if ev_type == "sleep_wake":
				old_pos, lap_pos = self.personality.move_to_spot("lap")
				if audible:
					self.audio.play("stretch_yawn", position=old_pos, voice_pitch=pitch, source="sleep_wake")
					self.audio.play_moving("paw_steps", old_pos, lap_pos, voice_pitch=pitch, source="sleep_wake")
					self.audio.play("welcome_home", position=lap_pos, voice_pitch=pitch, passive=True, source="sleep_wake")
					msg = _("電腦剛睡醒！{name}跟著伸了個大懶腰，小跑步過來跟你打招呼。").format(
						name=self.profile.name,
					)
					self._speak(msg)
				else:
					msg = _("{name}在桌面主房間跟著電腦一起醒來。").format(name=self.profile.name)
				self._log_event("SENSOR", "sleep_wake", msg, audible=audible)
				return {"event": "sleep_wake", "narration": msg}

			if ev_type == "battery_low":
				pct = int(ev.get("battery_percent") or 0)
				old_pos, desk_pos = self.personality.move_to_spot("desk_right")
				env = "intimate" if audible else "behind_door"
				pos = desk_pos if audible else (0.0, -2.0)
				if audible:
					self.audio.play_moving("paw_steps", old_pos, desk_pos, voice_pitch=pitch)
				self.audio.play("tail_thump", position=pos, urgent=True, acoustic_env=env)
				self.audio.play("meow_complain", position=pos, voice_pitch=pitch, acoustic_env=env)
				msg = _("電量只剩 {pct}% 了！{name}焦躁拍拍桌子催你快插上電源線！").format(
					pct=pct,
					name=self.profile.name,
				)
				# 低電量屬於保護電腦工作進度的重大提醒，即使異房或影音播放中也穿透提示
				self._speak(msg, urgent=True)
				self._log_event("SENSOR", "battery_low", msg, battery_percent=pct, audible=audible)
				return {"event": "battery_low", "battery_percent": pct, "narration": msg}

			if self.context.media_quiet or not audible:
				self._log_event("SENSOR", "sensor_blocked", f"影音或異房略過感測事件 {ev_type}", reason="media_or_inaudible", ev_type=ev_type)
				return None

			if ev_type == "power_plugged":
				pos = (self.personality.state.room_x, self.personality.state.room_y)
				self.audio.play("meow_curious", position=pos, voice_pitch=pitch, passive=True, source="power_plugged")
				msg = _("{name}聽見插上電源線的聲音，好奇湊過來聞了聞電線。").format(
					name=self.profile.name,
				)
				self._speak(msg)
				self._log_event("SENSOR", "power_plugged", msg, audible=audible)
				return {"event": "power_plugged", "narration": msg}

			if ev_type == "usb_connected":
				self.brain.observe_stimulus("usb_or_trash", now_ts=now)
				old_pos, vent_pos = self.personality.move_to_spot("pc_vent")
				self.audio.play_moving("paw_steps", old_pos, vent_pos, voice_pitch=pitch, source="usb_connected")
				self.audio.play("meow_curious", position=vent_pos, voice_pitch=pitch, passive=True, source="usb_connected")
				msg = _("感應到外接裝置插進電腦！{name}像聽到門鈴一樣豎起耳朵跑去嗅嗅。").format(
					name=self.profile.name,
				)
				self._speak(msg)
				self._log_event("SENSOR", "usb_connected", msg, audible=audible)
				return {"event": "usb_connected", "narration": msg}

			if ev_type == "recycle_bin_emptied":
				self.brain.observe_stimulus("usb_or_trash", now_ts=now)
				old_pos, trash_pos = self.personality.move_to_spot("desk_left")
				self.audio.play_moving("paw_steps", old_pos, trash_pos, voice_pitch=pitch, source="recycle_bin_emptied")
				self.audio.play("meow_complain", position=trash_pos, voice_pitch=pitch, passive=True, source="recycle_bin_emptied")
				msg = _("資源回收筒被清空了！{name}趴在桶邊看著空空的玩具箱喵一聲抱怨。").format(
					name=self.profile.name,
				)
				self._speak(msg)
				self._log_event("SENSOR", "recycle_bin_emptied", msg, audible=audible)
				return {"event": "recycle_bin_emptied", "narration": msg}

			if ev_type == "cpu_warm":
				weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
				old_pos, vent_pos = self.personality.move_to_spot("pc_vent")
				self.world.on_cat_visited_spot("pc_vent", weather, now)
				self.audio.play_moving("paw_steps", old_pos, vent_pos, voice_pitch=pitch)
				self.audio.play("purr_soft", position=vent_pos, voice_pitch=pitch)
				msg = _("電腦忙起來散熱口變暖了！{name}跑去散熱風旁邊趴著取暖呼嚕。").format(
					name=self.profile.name,
				)
				self._speak(msg)
				self.mark_dirty()
				self._log_event("SENSOR", "cpu_warm", msg, cpu_load=snap.cpu_load_pct, audible=audible)
				return {"event": "cpu_warm", "narration": msg}

			return None

	def tick_background(self, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""背景定時巡檢外層包覆：消化佇列、定時沖刷雜訊統計，並確保所有背景事件都有紀錄。"""
		res = self._tick_background_inner(now_ts)
		self.event_logger.flush_filtered_noise(force=False)
		if res is not None:
			ev_name = str(res.get("event") or res.get("kind") or res.get("action") or "background_event")
			if ev_name not in ("sleep_wake", "battery_low", "power_plugged", "usb_connected", "recycle_bin_emptied", "cpu_warm"):
				if ev_name == "brain_arc_step":
					cat = "BRAIN"
				elif ev_name in ("gift_drop", "jealous_attention", "care_reminder", "dream_talk", "air_hunter", "window_rival_drama", "started_hiding", "cup_push", "keyboard_walk"):
					cat = "CHAOS"
				elif ev_name in ("pomodoro_done", "sleep_purr_ended", "sleep_purr_tick", "lounge_together_done", "lounge_together_tick"):
					cat = "SYSTEM"
				else:
					cat = "WORLD"
				summary = str(res.get("narration") or res.get("intent") or ev_name)
				self._log_event(
					cat,
					ev_name,
					summary,
					cue=res.get("cue", ""),
					spot=res.get("target_spot", self.personality.state.current_spot),
					audible=res.get("audible", self._is_cat_audible("normal")),
				)
				self.notify_visual(cue=str(res.get("cue") or ""), event=ev_name)
		return res

	def _tick_background_inner(self, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""背景定時巡檢核心：先消化佇列，再將耗時系統感測移到鎖外執行，避免阻塞其他互動。"""
		self.drain_pending_events()
		run_sensor_poll = False
		with self._lock:
			now = self.clock() if now_ts is None else now_ts

			# 每約 5 秒若重要資料有變動就存檔；打字這類軟性計數每 60 秒才合併寫檔，避免拖慢磁碟
			if self._dirty and (now - self._last_flush_ts) >= 5.0:
				self.save_state(fsync=False)
				self._dirty = False
				self._soft_dirty = False
				self._last_flush_ts = now
				self._last_soft_flush_ts = now
			elif self._soft_dirty and (now - self._last_soft_flush_ts) >= 60.0:
				self.save_state(fsync=False)
				self._soft_dirty = False
				self._last_soft_flush_ts = now

			# 每次巡檢最先結算在線／離線養貓陪伴時間金幣，避免番茄鐘或助眠提前返回漏算
			comp_coins = self.economy.tick_companion_time(
				now_ts=now,
				today=self.personality.date_provider(),
				mood=self.personality.state.mood,
				placed_decor_ids=list(self.world.state.placed_decor.values()),
			)
			if comp_coins > 0:
				self.mark_soft_dirty()

			# 0. 檢查陪工番茄鐘是不是時間到了
			if self._pomodoro_end_ts is not None and now >= self._pomodoro_end_ts:
				minutes = self._pomodoro_minutes
				self._pomodoro_end_ts = None
				self.personality.record_diary("pomodoros_done", 1)
				self.personality.state.affinity = min(100, self.personality.state.affinity + 4)
				pomo_coins = self.economy.reward_pomodoro(self.personality.date_provider())
				# 完成專心任務的暖心獎勵：賞給主人 2 分鐘免費嚕肚肚不踢人的特權！
				self.personality.grant_free_belly(120.0, now)
				old_pos, lap_pos = self.personality.move_to_spot("lap")
				self.audio.play("pomodoro_chime", position=(0.0, 0.7), urgent=True)
				self.audio.play_moving("jump_desk", old_pos, lap_pos, voice_pitch=self.profile.effective_voice_pitch)
				self.audio.play("trill_greet", position=lap_pos, voice_pitch=self.profile.effective_voice_pitch)
				msg = _("專心滿{min}分鐘囉！{name}跳上桌「布嚕嚕！」誇你超棒，賺到 +{coins} 金幣，還賞你 2 分鐘免費嚕肚肚！").format(
					min=minutes,
					name=self.profile.name,
					coins=pomo_coins,
				)
				self._speak(msg, force=True, urgent=True)
				self.mark_dirty()
				return {"event": "pomodoro_done", "coins_gained": pomo_coins, "narration": msg}

			# 0.5 檢查枕邊呼嚕助眠模式（安靜呼吸呼嚕＋偶爾夢話，結束前自然平靜停止）
			if self._sleep_purr_end_ts is not None:
				if now >= self._sleep_purr_end_ts:
					self._sleep_purr_end_ts = None
					self._speak(_("枕邊呼嚕助眠結束囉，{name}也乖乖陪你睡在一旁。").format(name=self.profile.name))
					return {"event": "sleep_purr_ended"}
				if now >= self._next_sleep_pulse_ts:
					self._next_sleep_pulse_ts = now + 4.5
					self.audio.play(
						"purr_soft",
						position=(0.0, 0.2),
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env="intimate",
					)
					weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
					if weather == "rainy" and self.rng.random() < 0.35:
						self.audio.play_ambient_bed("soft_rain", position=(0.3, 2.0), acoustic_env="room_reverb", gain_scale=0.45)
					return {"event": "sleep_purr_tick", "cue": "purr_soft"}
				return None

			# 0.6 檢查「跟牠一起窩著放空」陪伴模式：讓牠乖乖窩腿上安靜呼嚕，時間到溫柔喚回
			if self._lounge_together_end_ts is not None:
				if now >= self._lounge_together_end_ts:
					self._lounge_together_end_ts = None
					self.personality.state.mood = min(100, self.personality.state.mood + 6)
					self.personality.state.affinity = min(100, self.personality.state.affinity + 3)
					self.audio.play("trill_greet", position=(0.0, 0.25), voice_pitch=self.profile.effective_voice_pitch, urgent=True)
					msg = _("一起放空{min}分鐘結束囉！{name}輕輕「布嚕～」一聲蹭蹭你，陪你精神滿滿回到電腦前。").format(
						min=self._lounge_together_minutes,
						name=self.profile.name,
					)
					self._speak(msg, force=True, urgent=True)
					self.mark_dirty()
					return {"event": "lounge_together_done", "narration": msg}
				if now >= self._next_lounge_pulse_ts:
					self._next_lounge_pulse_ts = now + 6.0
					self.audio.play_ambient_bed(
						"purr_soft",
						position=(0.0, 0.25),
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env="intimate",
						gain_scale=0.42,
					)
					return {"event": "lounge_together_tick", "cue": "purr_soft"}
				return None

			# 1. 先檢查有沒有正在倒數 1.5 秒的搗蛋需要結算
			completed = self.chaos.poll_pending_mischief(self.profile.name, now)
			if completed is not None:
				if completed.get("kind") == "cup_push":
					self.world.on_cup_knocked()
					self.mark_dirty()
				self._play_outcome_audio(completed, urgent=True)
				self._speak(str(completed.get("narration") or ""))
				return completed

			# 1.5 持續推進屋內外日照、蒸發與毛溫體感（純算術零阻塞）
			self.brain.decay_drives(now)
			life_ev = life_service.tick_life_features(self, now)
			if life_ev is not None:
				return life_ev
			# 單一真實世界鐵律：貓咪外出遊蕩不在家時，全面暫停所有室內貓腦、房間移動、送禮與生活事件
			if self.life.is_wandering_out(now):
				return None
			self.world.update_environment(
				self.personality.hour_provider(),
				self.personality.get_effective_weather(self.profile.preferences.weather_mode),
				now,
				water_decay_factor=self.economy.get_facility_decay_factor("water"),
				unlocked_zones=self.economy.state.unlocked_zones,
			)

			# 1.7 頂級設備自動維護：自動餵食器、恆溫飲水機與智慧貓砂屋會自己補水、添乾乾、清砂（純算術、不阻塞）
			care_service.run_auto_facilities(self, now)

			# 1.8 預約在鎖外輪詢 Windows 硬體、電量與回收筒（絕不在持有 self._lock 時呼叫 Win32 API）
			if self.system_sensors is not None and now >= self._next_sensor_poll_ts:
				self._next_sensor_poll_ts = now + 45.0
				run_sensor_poll = True

		if run_sensor_poll:
			sensor_ev = self.poll_system_sensors(now)
			if sensor_ev is not None:
				return sensor_ev

		with self._lock:
			# 2. 更新飽足度消化與長期冷落檢查（含居家設備升級減緩與房間舒適度加成）
			comfort_score = self.economy.calculate_comfort_score(self.world.state.placed_decor.values())
			decay_event = self.personality.update_time_decay(
				now,
				hunger_decay_factor=self.economy.get_facility_decay_factor("bowl"),
				litter_decay_factor=self.economy.get_facility_decay_factor("litter"),
				comfort_bonus=comfort_score,
			)
			# 非目前互動中的室友貓咪也同步自然生活代謝
			for idx, slot in enumerate(self._cat_roster):
				if idx != self._active_cat_index:
					slot["personality"].update_time_decay(
						now,
						hunger_decay_factor=self.economy.get_facility_decay_factor("bowl"),
						litter_decay_factor=self.economy.get_facility_decay_factor("litter"),
						comfort_bonus=comfort_score,
					)
			if decay_event == "started_hiding":
				self.save_state()
				msg = _("{name}覺得太久沒被理會，自己躲進房間角落了。").format(name=self.profile.name)
				self._speak(msg)
				return {"event": "started_hiding", "narration": msg}

			if self.personality.state.focus_mode or self.personality.state.hiding:
				return None

			if self._is_meeting_muted():
				return None

			# 2.5 統一生理休息狀態機：讓貓咪會自然進入「放空」或「熟睡」，不會一直忙個不停
			rest_ev = self.personality.evaluate_rest_cycle(
				now,
				presence_level=self.profile.preferences.presence_level,
			)
			if rest_ev is not None:
				if self._is_cat_audible("normal"):
					self._play_outcome_audio(rest_ev)
					self._speak_ambient(str(rest_ev.get("narration") or ""))
				self.mark_dirty()
				return rest_ev

			activity_mode = self.personality.get_activity_mode(now)

			# 2.6 跨房串門子 AI：貓在次要房間時立即檢查是否該回房；在主房間時改為每 45~90 秒才檢查一次，避免切窗就秒推門
			visit_ev: Optional[Dict[str, object]] = None
			if self.world.state.cat_room_id != "desktop_home":
				visit_ev = self.world.evaluate_room_visit(
					now_ts=now,
					door_mode=self.profile.preferences.door_mode,
					activity_mode=activity_mode,
					clingy=self.personality.state.clingy,
					boldness=self.profile.boldness,
					last_interaction_ts=self.personality.state.last_interaction_ts,
					energy=self.personality.state.energy,
				)
			elif now >= self._next_visit_check_ts:
				self._next_visit_check_ts = now + self.rng.uniform(45.0, 90.0)
				visit_ev = self.world.evaluate_room_visit(
					now_ts=now,
					door_mode=self.profile.preferences.door_mode,
					activity_mode=activity_mode,
					clingy=self.personality.state.clingy,
					boldness=self.profile.boldness,
					last_interaction_ts=self.personality.state.last_interaction_ts,
					energy=self.personality.state.energy,
				)
			if visit_ev is not None:
				pitch = self.profile.effective_voice_pitch
				if visit_ev["event"] == "cat_entered_room":
					self.audio.play("door_scratch", position=(0.0, -2.1), voice_pitch=pitch, acoustic_env="behind_door", source="cat_entered_room")
					self.audio.play_moving("paw_steps", (0.0, -2.0), (0.3, 0.5), voice_pitch=pitch, acoustic_env="intimate", source="cat_entered_room")
					self.audio.play("trill_greet", position=(0.3, 0.5), voice_pitch=pitch, passive=True, source="cat_entered_room")
					msg = _("{name}自己推開門縫跑進「{room}」找你了！").format(
						name=self.profile.name,
						room=ROOM_LABELS.get(str(visit_ev.get("room_id")), _("你的視窗")),
					)
					self._speak_ambient(msg)
					self.mark_dirty()
					return {"event": "cat_entered_room", "narration": msg, **visit_ev}
				if not self.context.media_quiet:
					self.audio.play_moving("paw_steps", (0.3, 0.5), (0.0, -2.0), voice_pitch=pitch, acoustic_env="intimate")
				msg = _("{name}逛夠了，自己走出門回桌面主房間休息去了。").format(name=self.profile.name)
				self._speak_ambient(msg)
				self.mark_dirty()
				return {"event": "cat_returned_home", "narration": msg, **visit_ev}

			# 3. 重大事件：偶爾叼禮物過來（熟睡時不突然打擾；異房或看影片都允許跨門提醒）
			if activity_mode != "sleeping" and now >= self._next_gift_ts:
				self._next_gift_ts = now + self.rng.uniform(1200.0, 2400.0)
				return self.trigger_gift_event()

			# 正在看影片或聽歌時，略過一般環境音、吃醋與搗蛋，避免干擾視聽
			if self.context.media_quiet:
				return None

			audible = self._is_cat_audible("normal")

			# 熟睡打盹中：只允許原本正在收尾的深睡弧結束，其餘時間只隔幾分鐘在原地極輕呼嚕或說夢話
			if activity_mode == "sleeping":
				if self.brain.active_arc is not None and self.brain.active_arc.intent == "deep_nap":
					arc_step_info = self.brain.poll_arc_step(now)
					if arc_step_info is not None:
						return self._execute_brain_arc_step(arc_step_info, now)
				if now >= self._next_rest_breath_ts:
					presence_mult = {"high": 0.7, "normal": 1.0, "low": 1.6}.get(
						self.profile.preferences.presence_level,
						1.0,
					)
					self._next_rest_breath_ts = now + self.rng.uniform(180.0, 360.0) * presence_mult
					breath_cue = self.rng.choice(["purr_soft", "purr_soft", "sleepy_sigh", "meow_lazy"])
					if audible:
						pos = (self.personality.state.room_x, self.personality.state.room_y)
						env = SPOT_ACOUSTICS.get(self.personality.state.current_spot, "intimate")
						self.audio.play_ambient_bed(
							breath_cue,
							position=pos,
							voice_pitch=self.profile.effective_voice_pitch,
							acoustic_env=env,
							gain_scale=0.32,
						)
					return {"event": "rest_breath", "mode": "sleeping", "audible": audible, "cue": breath_cue}
				return None

			# 3.4 貓咪主動踩奶討摸、鄰居貓隔著窗戶串門子（同房、清醒且聽得見才演）
			if audible and activity_mode == "awake":
				knead_ev = care_service.maybe_start_knead(self, now)
				if knead_ev is not None:
					return knead_ev
				neighbor_ev = care_service.maybe_start_neighbor_visit(self, now)
				if neighbor_ev is not None:
					return neighbor_ev

			# 3.5 吃醋爭寵檢查：在聊天軟體或編輯器打很久沒理貓咪時會擠上來討拍（同房且清醒才演）
			if audible and activity_mode == "awake":
				jealous_ev = self.context.check_jealousy_trigger(self.personality.state.last_interaction_ts, now)
				if jealous_ev is not None:
					j_res = self.personality.trigger_jealousy()
					self._play_outcome_audio(j_res, urgent=True)
					self._speak(str(j_res.get("narration") or ""))
					return {"event": "jealous_attention", **j_res}

			# 4. 陪工共鳴：你剛打完一段字停下來喘口氣，同房時貓咪會靠過來蹭你或輕呼嚕
			pause_event = self.context.check_typing_pause() if audible else None
			if pause_event is not None:
				old_pos, lap_pos = self.personality.move_to_spot("lap")
				self.audio.play_moving("jump_desk", old_pos, lap_pos, voice_pitch=self.profile.effective_voice_pitch)
				self.audio.play("nuzzle_purr", position=lap_pos, voice_pitch=self.profile.effective_voice_pitch)
				self._speak(_("辛苦了，{name}跳到你手腕旁輕輕呼嚕陪著你。").format(name=self.profile.name))
				return {"event": "typing_pause", "cue": "nuzzle_purr"}

			# 5. 溫柔照顧提醒（冷卻 10 分鐘）：極餓／貓砂極髒屬於重大通知，就算人在其他視窗也會隔門穿透提醒！
			if now >= self._next_care_check_ts:
				self._next_care_check_ts = now + 180.0
				if (now - self._last_care_reminder_ts) >= 600.0:
					care_msg = self.personality.check_care_reminder()
					if care_msg is not None:
						is_critical_care = (
							self.personality.state.satiety <= 20
							or self.personality.state.litter_cleanliness <= 25
						)
						if audible or is_critical_care:
							self._last_care_reminder_ts = now
							if not audible:
								care_msg["acoustic_env"] = "behind_door"
								care_msg["pos"] = (0.0, -2.0)
								care_msg["start_pos"] = None
							self._play_outcome_audio(
								care_msg,
								urgent=is_critical_care,
								passive=not is_critical_care,
								source="care_reminder",
							)
							self._speak(str(care_msg.get("narration") or ""), urgent=is_critical_care)
							return {"event": "care_reminder", **care_msg}

			# 5.5 趣味劇場（只有同房且清醒才上演）
			if audible and activity_mode == "awake" and now >= self._next_theater_ts:
				self._next_theater_ts = now + self.rng.uniform(720.0, 1500.0)
				if not self.context.is_user_reading(now):
					phase = self.personality.get_circadian_phase()
					if phase == "afternoon_nap" or self.personality.get_emotional_state(now) == "food_coma":
						self.personality.rotate_sleep_pose()
						dream = self.chaos.create_dream_talk_event(
							self.profile.name,
							self.personality.state.current_spot,
						)
						self._play_outcome_audio(dream, passive=True, source="dream_talk")
						self._speak(str(dream.get("narration") or ""))
						return {"event": "dream_talk", **dream}
					if self.rng.random() < 0.5:
						return self.trigger_air_hunter()
					return self.trigger_window_rival()

			# 6. 調皮小搗蛋（同房、清醒活躍且環境安全時發生）
			if audible and activity_mode == "awake" and now >= self._next_mischief_ts:
				self._next_mischief_ts = now + self.rng.uniform(540.0, 1200.0)
				if (
					self.personality.state.energy >= 65
					and not self.context.is_protected_focus
					and not self.context.is_user_reading(now)
				):
					candidates = ["cup_push"]
					if self.context.is_mischief_safe():
						candidates.append("keyboard_walk")
					kind = self.rng.choice(candidates)
					return self.trigger_mischief_event(kind)

			# 6.2 先推進正在演出中的「超小神經貓腦微行為弧」
			arc_step_info = self.brain.poll_arc_step(now)
			if arc_step_info is not None:
				return self._execute_brain_arc_step(arc_step_info, now)

			# 6.5 世界因果自主生活（放空休息時不亂跳起來撥球）
			if activity_mode == "awake" and now >= self._next_world_step_ts:
				self._next_world_step_ts = now + self._compute_next_world_delay()
				return self.run_world_step(now)

			# 6.8 若沒有正在演出的行為弧且留白時間到，請神經貓腦推論並展開下一個連續行為弧
			if self.brain.active_arc is None and now >= self._next_brain_arc_ts:
				delay_mult = 1.8 if activity_mode == "lounging" else 1.0
				self._next_brain_arc_ts = now + self._compute_next_brain_delay() * delay_mult
				snapshot = self._build_brain_snapshot(now)
				if activity_mode == "lounging":
					snapshot["allowed_intents"] = (
						"deep_nap",
						"groom_relax",
						"warm_spot",
						"cling_quiet",
						"loaf_watch",
						"stretch_shift",
					)
				self.brain.start_new_arc(self.profile.name, snapshot, now)
				first_step = self.brain.poll_arc_step(now)
				if first_step is not None:
					return self._execute_brain_arc_step(first_step, now)

			if now >= self._next_ambient_ts:
				user_active = self.context.is_user_actively_typing()
				amb_mult = 1.8 if activity_mode == "lounging" else 1.0
				newbie_mult = 1.35 if self._is_newbie_grace_active(now) else 1.0
				self._next_ambient_ts = now + self.personality.compute_next_ambient_delay_sec(
					user_active,
					presence_level=self.profile.preferences.presence_level,
				) * amb_mult * newbie_mult
				if activity_mode == "lounging":
					cue = self.rng.choice(["purr_soft", "ambient_groom", "sleepy_sigh"])
					if audible:
						pos = (self.personality.state.room_x, self.personality.state.room_y)
						env = SPOT_ACOUSTICS.get(self.personality.state.current_spot, "intimate")
						self.audio.play_ambient_bed(
							cue,
							position=pos,
							voice_pitch=self.profile.effective_voice_pitch,
							acoustic_env=env,
							gain_scale=0.38,
						)
					return {"event": "lounge_ambient", "mode": "lounging", "audible": audible, "cue": cue}

				# 在桌面主房間且擺有裝飾時，35% 機率優先去玩主人擺設的立體聲學物件！
				if (
					self.world.state.cat_room_id == "desktop_home"
					and self.world.state.placed_decor
					and self.rng.random() < 0.35
				):
					decor_ev = self.world.pick_decor_activity(
						self.profile.name,
						allowed_slots=self.economy.get_unlocked_slot_ids(),
					)
					if decor_ev is not None:
						if audible:
							self.audio.play(
								str(decor_ev["cue"]),
								position=decor_ev["pos"],  # type: ignore[arg-type]
								voice_pitch=self.profile.effective_voice_pitch,
								acoustic_env=str(decor_ev["acoustic_env"]),
								passive=True,
								source="decor_activity",
							)
							fc = decor_ev.get("followup_cue")
							if isinstance(fc, str):
								self.audio.play(
									fc,
									position=decor_ev["pos"],  # type: ignore[arg-type]
									voice_pitch=self.profile.effective_voice_pitch,
									acoustic_env=str(decor_ev["acoustic_env"]),
									gain_scale=0.65,
									passive=True,
									source="decor_activity:followup",
								)
							self._speak_ambient(str(decor_ev["narration"]))
						self.world.state.last_cat_action_summary = str(decor_ev["narration"])
						return {"event": "decor_activity", "audible": audible, **decor_ev}

				# 55% 機率從 120 個真實貓咪生活事件庫選出新鮮不重複的生活切片演出
				if LIVING_EVENT_CATALOG and self.rng.random() < 0.55:
					return self.trigger_living_event(now_ts=now, speak_via_ambient=True)

				phase = self.personality.get_circadian_phase()
				weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
				sunbathing = self.personality.is_sunbathing(self.profile.preferences.weather_mode)
				activity = self.chaos.pick_living_room_activity(
					current_spot=self.personality.state.current_spot,
					phase=phase,
					mood=self.personality.state.mood,
					energy=self.personality.state.energy,
					placed_furniture=list(self.world.state.placed_decor.values()),
					weather=weather,
					midnight_zoomies_enabled=self.profile.preferences.midnight_zoomies_enabled,
					mastered_tricks=self.personality.get_mastered_tricks(),
					emotional_state=self.personality.get_emotional_state(now),
					sunbathing=sunbathing,
					favorite_spot=self.profile.favorite_spot,
					playful=self.personality.state.playful,
					clingy=self.personality.state.clingy,
					boldness=self.profile.boldness,
					gluttony=self.profile.gluttony,
					unlocked_zones=self.economy.state.unlocked_zones,
				)
				target_spot = str(activity["target_spot"])
				self.world.on_cat_visited_spot(target_spot, weather, now)
				acoustic_env = str(activity.get("acoustic_env") or "intimate")
				old_pos, new_pos = self.personality.move_to_spot(target_spot)
				if audible:
					move_cue = activity.get("move_cue")
					if isinstance(move_cue, str) and old_pos != new_pos:
						self.audio.play_moving(
							move_cue,
							old_pos,
							new_pos,
							voice_pitch=self.profile.effective_voice_pitch,
							acoustic_env=acoustic_env,
						)
					self.audio.play(
						str(activity["cue"]),
						position=new_pos,
						voice_pitch=self.profile.effective_voice_pitch,
						acoustic_env=acoustic_env,
						passive=True,
						source="ambient",
					)
					spontaneous_msg = activity.get("narration")
					if isinstance(spontaneous_msg, str) and spontaneous_msg:
						self._speak_ambient(spontaneous_msg)
				return {"event": "ambient", "audible": audible, **activity}

			return None

	def toggle_pomodoro(self, minutes: int = 25) -> Dict[str, object]:
		"""開啟或取消「貓咪陪工番茄鐘」（時間到貓咪會跳上桌催你休息）。"""
		with self._lock:
			now = self.clock()
			if self._pomodoro_end_ts is not None:
				self._pomodoro_end_ts = None
				msg = _("已取消陪工番茄鐘，{name}自由活動去囉。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"active": False, "narration": msg}

			self._pomodoro_minutes = max(1, minutes)
			self._pomodoro_end_ts = now + (self._pomodoro_minutes * 60.0)
			old_pos, desk_pos = self.personality.move_to_spot("desk_left")
			self.audio.play_moving("paw_steps", old_pos, desk_pos, voice_pitch=self.profile.effective_voice_pitch)
			self.audio.play("purr_soft", position=desk_pos, voice_pitch=self.profile.effective_voice_pitch)
			msg = _("開始{min}分鐘陪工番茄鐘，{name}先趴在桌旁陪你專心。").format(
				min=self._pomodoro_minutes,
				name=self.profile.name,
			)
			self._speak(msg, force=True)
			return {"active": True, "minutes": self._pomodoro_minutes, "narration": msg}

	def read_daily_diary(self) -> str:
		"""念出今天你和貓咪一起經歷的每日小日記。"""
		with self._lock:
			diary_text = self.personality.get_daily_diary_text()
			self._speak(diary_text, force=True)
			return diary_text

	def cycle_weather_mode(self) -> str:
		"""切換房間的季節天氣氛圍（自動季節／雨天／暖冬／晴天）。"""
		return self._cycle_pref_option(
			"weather_mode",
			WEATHER_MODES,
			WEATHER_LABELS,
			_("天氣氛圍已切到：{label}。"),
			on_after=lambda mode: self.audio.play("soft_rain", position=(0.3, 2.0)) if mode == "rainy" else None,
		)

	def create_wand_session(self) -> WandGameSession:
		"""建立一場新的 3D 空間逗貓棒小遊戲。"""
		with self._lock:
			return WandGameSession(
				cat_name=self.profile.name,
				voice_pitch=self.profile.effective_voice_pitch,
				rng=self.rng,
				clock=self.clock,
			)

	def finish_wand_session(self, session: WandGameSession) -> str:
		"""結束逗貓棒遊戲，結算最高分、設定玩嗨興奮狀態，並記進今日小日記。"""
		with self._lock:
			if session.rounds > 0:
				now = self.clock()
				self.personality.record_diary("wand_games_played", 1)
				self.personality.state.playful = min(99, self.personality.state.playful + 2)
				self.personality.state.affinity = min(100, self.personality.state.affinity + 3)
				self.personality.state.mood = min(100, self.personality.state.mood + 10)
				self.personality.set_emotional_state("excited", 300.0, now)
				if session.score > self.personality.state.wand_best_score:
					self.personality.state.wand_best_score = session.score
				if session.score >= 50:
					self.personality.record_milestone("wand_50")
				coins = self.economy.reward_daily_care(
					"game_wand",
					self.personality.date_provider(),
					5 if session.score >= 20 else 3,
				)
				self.save_state()
			else:
				coins = 0
			summary = session.get_summary()
			if coins > 0:
				summary += _("（今日首場逗貓棒 +{coins} 金幣）").format(coins=coins)
			self._speak(summary, force=True)
			return summary

	def chat_with_cat(self) -> Dict[str, object]:
		"""跟貓咪聊兩句：依當下心情與連聊次數發出不同真實貓叫接腔或頂嘴。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("{name}還在專注休息，解除專注就能跟牠聊天。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}
			now = self.clock()
			brain_fb = self.brain.on_user_interaction("chat", self.personality.hour_provider(), now)
			self.brain.observe_stimulus("affection", intensity=0.6, now_ts=now)
			result = self.personality.handle_chat(
				weather_mode=self.profile.preferences.weather_mode,
				now_ts=now,
			)
			flavor = str(brain_fb.get("flavor_note") or "")
			if flavor and isinstance(result.get("narration"), str):
				result["narration"] = f"{result['narration']}（{flavor}）"
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.mark_dirty()
			return result

	def pat_cat_butt(self) -> Dict[str, object]:
		"""輕輕拍貓屁股：依貓咪天生體質決定是爽到大呼嚕還是回頭抗議。"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，先讓{name}安靜休息喔。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}
			now = self.clock()
			self.brain.on_user_interaction("pat_butt", self.personality.hour_provider(), now)
			result = self.personality.handle_pat_butt(now)
			if result.get("outcome") == "butt_protest":
				self.brain.observe_stimulus("startle", intensity=0.5, now_ts=now)
			else:
				self.brain.observe_stimulus("affection", intensity=0.7, now_ts=now)
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""))
			self.mark_dirty()
			return result

	def give_catnip(self) -> Dict[str, object]:
		"""每天一次撒貓薄荷：讓貓咪進入 60 秒微醺翻滾模式，肚肚也能隨便嚕！"""
		with self._lock:
			if self.personality.state.focus_mode:
				msg = _("專注模式中，別在工作時撒貓薄荷讓{name}翻滾喔！").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "blocked_by_focus", "narration": msg}
			result = self.personality.handle_give_catnip(self.clock())
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""), force=True)
			self.save_state()
			return result

	def toggle_sleep_purr(self, minutes: int = 15) -> Dict[str, object]:
		"""開啟或關閉「枕邊呼嚕助眠」：貼耳放穩定真貓呼嚕 15 分鐘後自動靜音結束。"""
		with self._lock:
			now = self.clock()
			if self._sleep_purr_end_ts is not None:
				self._sleep_purr_end_ts = None
				self.audio.stop_all()
				msg = _("已關閉枕邊呼嚕助眠模式。").format()
				self._speak(msg, force=True)
				return {"active": False, "narration": msg}

			self._sleep_purr_minutes = max(1, minutes)
			self._sleep_purr_end_ts = now + (self._sleep_purr_minutes * 60.0)
			self._next_sleep_pulse_ts = now
			self.personality.move_to_spot("lap")
			self.audio.play(
				"purr_soft",
				position=(0.0, 0.2),
				voice_pitch=self.profile.effective_voice_pitch,
				urgent=True,
				acoustic_env="intimate",
			)
			msg = _("開啟{min}分鐘枕邊呼嚕助眠，{name}趴到你枕頭邊輕輕呼嚕了。").format(
				min=self._sleep_purr_minutes,
				name=self.profile.name,
			)
			self._speak(msg, force=True)
			return {"active": True, "minutes": self._sleep_purr_minutes, "narration": msg}

	def toggle_lounge_together(self, minutes: int = 5) -> Dict[str, object]:
		"""開啟或結束「跟牠一起窩著放空」：貓咪跳上腿窩成毛球安靜陪你休息。"""
		with self._lock:
			now = self.clock()
			if self._lounge_together_end_ts is not None:
				self._lounge_together_end_ts = None
				self.audio.stop_ambient()
				msg = _("已結束一起窩著放空，{name}慢慢伸展身體回到書桌旁。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"active": False, "narration": msg}

			self._lounge_together_minutes = max(1, minutes)
			self._lounge_together_end_ts = now + (self._lounge_together_minutes * 60.0)
			self._next_lounge_pulse_ts = now + 4.0
			self.personality.enter_rest_mode("lounging", self._lounge_together_minutes * 60.0, now, spot="lap")
			self.audio.play("jump_desk", position=(0.0, 0.25), voice_pitch=self.profile.effective_voice_pitch, urgent=True)
			self.audio.play("knead_blanket", position=(0.0, 0.25), voice_pitch=self.profile.effective_voice_pitch)
			msg = _("開啟{min}分鐘一起窩著放空，{name}跳上你的腿踩了兩下窩成一顆毛球安靜陪你休息。").format(
				min=self._lounge_together_minutes,
				name=self.profile.name,
			)
			self._speak(msg, force=True)
			self.mark_dirty()
			return {"active": True, "minutes": self._lounge_together_minutes, "narration": msg}

	def accept_play_invite(self) -> Dict[str, object]:
		"""回應貓咪主動推球到你手邊的邀玩：把球滾出去讓牠飛撲，建立雙向默契。"""
		with self._lock:
			now = self.clock()
			if not self.personality.has_active_play_invite(now):
				msg = _("{name}現在沒在等接球，不過牠抬頭看了你一眼。").format(name=self.profile.name)
				self._speak(msg, force=True)
				return {"outcome": "no_invite", "narration": msg}

			self.personality.clear_play_invite()
			self.personality.wake_up(now, reason="play_invite")
			# 貓咪自己主動把球推來邀玩，代表已經卸下防心、信任度大幅提升
			self.life.new_home.build_trust(60)
			s = self.personality.state
			s.mood = min(100, s.mood + 10)
			s.affinity = min(100, s.affinity + 5)
			s.energy = max(10, s.energy - 4)
			self.personality.record_diary("play_sessions", 1)

			end_spot = self.rng.choice(["desk_left", "cardboard_box", "scratch_post"])
			start_pos = ROOM_SPOTS["desk_right"][0]
			end_pos = ROOM_SPOTS[end_spot][0]
			self.world.state.bell_ball_spot = end_spot
			self.personality.move_to_spot(end_spot)
			pitch = self.profile.effective_voice_pitch
			self.audio.play_moving("ball_roll", start_pos, end_pos, voice_pitch=pitch, urgent=True)
			self.audio.play("paw_dash", position=end_pos, voice_pitch=pitch)
			self.audio.play("trill_greet", position=end_pos, voice_pitch=pitch)
			msg = _("你順手把球滾回房間！{name}開心「布嚕！」一聲飛撲過去接住，心情超好！").format(
				name=self.profile.name,
			)
			self._speak(msg, force=True)
			self.save_state()
			return {"outcome": "accepted_invite", "target_spot": end_spot, "narration": msg}

	def create_fetch_session(self) -> FetchGameSession:
		"""開啟一場「3D 你丟我撿」聽覺小遊戲會話。"""
		with self._lock:
			now = self.clock()
			self.personality.wake_up(now, reason="fetch_game")
			s = self.personality.state
			return FetchGameSession(
				cat_name=self.profile.name,
				tsundere=s.tsundere,
				playful=s.playful,
				gluttony=self.profile.gluttony,
				boldness=self.profile.boldness,
				rng=self.rng,
			)

	def finish_fetch_session(self, session: FetchGameSession) -> str:
		"""結算「3D 你丟我撿」戰績，更新最高連擊與心情並存檔。"""
		with self._lock:
			if session.finished:
				return session.get_summary()
			session.finished = True
			s = self.personality.state
			if session.throws > 0:
				s.mood = min(100, s.mood + min(15, 4 + session.catches * 2))
				s.affinity = min(100, s.affinity + min(8, 2 + session.catches))
				s.energy = max(15, s.energy - min(18, session.throws * 3))
				if session.best_streak > s.fetch_best_streak:
					s.fetch_best_streak = session.best_streak
				self.personality.record_diary("play_sessions", 1)
				self.personality._drift_trait("playful", 1)
				self.personality.set_emotional_state("excited", 300.0, self.clock())
				coins = self.economy.reward_daily_care(
					"game_fetch",
					self.personality.date_provider(),
					5 if session.catches >= 2 else 3,
				)
			else:
				coins = 0
			summary = session.get_summary()
			if coins > 0:
				summary += _("（今日首場你丟我撿 +{coins} 金幣）").format(coins=coins)
			self._speak(summary, force=True)
			self.save_state()
			return summary

	def _compute_next_world_delay(self) -> float:
		"""依玩家選定的存在感檔位，決定貓咪下一次在房間自主生活演進的間隔秒數。"""
		presence = self.profile.preferences.presence_level
		if presence == "high":
			return self.rng.uniform(35.0, 55.0)
		if presence == "low":
			return self.rng.uniform(120.0, 190.0)
		return self.rng.uniform(65.0, 110.0)

	def _compute_next_brain_delay(self) -> float:
		"""依存在感檔位決定兩個神經行為弧之間的自然留白秒數。"""
		presence = self.profile.preferences.presence_level
		if presence == "high":
			return self.rng.uniform(18.0, 32.0)
		if presence == "low":
			return self.rng.uniform(75.0, 130.0)
		return self.rng.uniform(35.0, 65.0)

	def _build_brain_snapshot(self, now: float) -> Dict[str, object]:
		"""彙整房間物理狀態、性格、電腦感測與主人忙碌程度，交給超小神經網路推論。"""
		s = self.personality.state
		weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
		allow_mischief = (
			s.energy >= 55
			and not self.context.is_protected_focus
			and not self.context.is_user_reading(now)
		)
		return {
			"satiety": s.satiety,
			"energy": s.energy,
			"mood": s.mood,
			"playful": s.playful,
			"clingy": s.clingy,
			"tsundere": s.tsundere,
			"last_interaction_ts": s.last_interaction_ts,
			"current_spot": s.current_spot,
			"weather": weather,
			"hour": self.personality.hour_provider(),
			"pc_heat_warm": self.world.state.pc_heat_warm,
			"sunlight_spot": self.world.state.sunlight_spot,
			"owner_busy": self.context.is_user_actively_typing(now) or self.context.is_user_reading(now),
			"food_bowl_level": self.world.state.food_bowl_level,
			"water_bowl_level": self.world.state.water_bowl_level,
			"desk_cup_knocked": self.world.state.desk_cup_knocked,
			"bell_ball_spot": self.world.state.bell_ball_spot,
			"allow_mischief": allow_mischief,
		}

	def _execute_brain_arc_step(
		self,
		arc_step_info: Dict[str, object],
		now: float,
	) -> Dict[str, object]:
		"""演出貓腦微行為弧的單一小階段：播 3D 空間細微聲景、同步世界狀態並低調記錄。"""
		intent = str(arc_step_info["intent"])
		step = arc_step_info["step"]  # type: ignore[assignment]
		s = self.personality.state
		weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)

		target_spot = str(step.target_spot)
		self.world.on_cat_visited_spot(target_spot, weather, now)
		old_pos, new_pos = self.personality.move_to_spot(target_spot)
		acoustic_env = SPOT_ACOUSTICS.get(target_spot, "intimate")
		pitch = self.profile.effective_voice_pitch
		audible = self._is_cat_audible("normal")

		if audible:
			if step.move_cue and old_pos != new_pos:
				self.audio.play_moving(
					step.move_cue,
					old_pos,
					new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
					gain_scale=0.58,
				)
				self._play_accessory_accent(new_pos, acoustic_env)

			if step.use_ambient_track:
				self.audio.play_ambient_bed(
					step.cue,
					position=new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
					gain_scale=step.gain_scale,
				)
			else:
				self.audio.play(
					step.cue,
					position=new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
					gain_scale=step.gain_scale,
					passive=True,
					source=f"brain:{intent}:{step.stage_name}",
				)

		# 吃喝微動作與世界碗量連動
		if intent == "seek_food_water":
			if step.stage_name == "crunch_kibble" and self.world.state.food_bowl_level >= 15:
				self.world.state.food_bowl_level = max(0, self.world.state.food_bowl_level - 12)
				s.satiety = min(100, s.satiety + 10)
			elif step.stage_name == "lap_water" and self.world.state.water_bowl_level >= 15:
				self.world.state.water_bowl_level = max(0, self.world.state.water_bowl_level - 8)

		s.mood = max(0, min(100, s.mood + step.mood_delta))
		s.energy = max(0, min(100, s.energy + step.energy_delta))

		if step.triggers_cup_mischief and not self.context.is_protected_focus and not self.context.is_user_reading(now):
			self.trigger_mischief_event("cup_push")

		if step.triggers_play_invite and not self.context.media_quiet and not self.personality.state.focus_mode:
			self.world.state.bell_ball_spot = "desk_right"
			self.personality.start_play_invite(60.0, now)

		if step.enters_rest_mode in ("sleeping", "lounging") and self.personality.get_activity_mode(now) == "awake":
			rest_dur = 900.0 if step.enters_rest_mode == "sleeping" else 360.0
			self.personality.enter_rest_mode(step.enters_rest_mode, rest_dur, now, spot=target_spot)

		if step.story_line and audible:
			self._speak_ambient(step.story_line)

		self.mark_dirty()
		return {
			"event": "brain_arc_step",
			"intent": intent,
			"stage": step.stage_name,
			"target_spot": target_spot,
			"cue": step.cue,
			"audible": audible,
			"is_last": bool(arc_step_info.get("is_last")),
		}

	def run_world_step(self, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""推動一次完整的世界因果循環：貓咪依碗量、日照與物件現況自己行動並留下痕跡。"""
		with self._lock:
			now = self.clock() if now_ts is None else now_ts
			s = self.personality.state
			weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
			hour = self.personality.hour_provider()
			step = self.world.decide_autonomous_step(
				cat_name=self.profile.name,
				current_spot=s.current_spot,
				satiety=s.satiety,
				energy=s.energy,
				mood=s.mood,
				weather=weather,
				hour=hour,
				now_ts=now,
				unlocked_zones=self.economy.state.unlocked_zones,
			)
			s.satiety = max(0, min(100, s.satiety + int(step.get("satiety_delta") or 0)))
			s.mood = max(0, min(100, s.mood + int(step.get("mood_delta") or 0)))

			target_spot = str(step["target_spot"])
			acoustic_env = str(step.get("acoustic_env") or "intimate")
			old_pos, new_pos = self.personality.move_to_spot(target_spot)
			pitch = self.profile.effective_voice_pitch
			audible = self._is_cat_audible("normal")

			if audible:
				move_cue = step.get("move_cue")
				if isinstance(move_cue, str) and old_pos != new_pos:
					self.audio.play_moving(
						move_cue,
						old_pos,
						new_pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
					)

				# 撥鈴鐺球時，特別讓球聲從原本停放的座標真實滾到新角落的座標
				if step.get("action") == "bat_bell_ball":
					from_id = str(step.get("ball_from_spot") or target_spot)
					to_id = str(step.get("ball_to_spot") or target_spot)
					ball_start = ROOM_SPOTS.get(from_id, ROOM_SPOTS[target_spot])[0]
					ball_end = ROOM_SPOTS.get(to_id, ROOM_SPOTS[target_spot])[0]
					self.audio.play_moving(
						str(step["cue"]),
						ball_start,
						ball_end,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
					)
				else:
					self.audio.play(
						str(step["cue"]),
						position=new_pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
						passive=True,
						source=f"world:{step.get('action', '')}",
					)

				followup = step.get("followup_cue")
				if isinstance(followup, str):
					self.audio.play(
						followup,
						position=new_pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
						passive=True,
						source=f"world:{step.get('action', '')}:followup",
					)

			msg = step.get("narration")
			if isinstance(msg, str) and msg:
				self._speak(msg)

			self.mark_dirty()
			return {"event": "world_step", **step}

	def listen_room(self) -> Dict[str, object]:
		"""靜靜聽整個房間與窗外的真實狀況：在貓咪目前座標放出呼吸聲並報告世界現況。"""
		with self._lock:
			now = self.clock()
			weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
			self.world.update_environment(self.personality.hour_provider(), weather, now)
			spot = self.personality.state.current_spot
			pos = (self.personality.state.room_x, self.personality.state.room_y)
			env = SPOT_ACOUSTICS.get(spot, "intimate")
			pitch = self.profile.effective_voice_pitch
			away = self.life.is_wandering_out(now)
			if not away:
				self.audio.play("purr_soft", position=pos, voice_pitch=pitch, urgent=True, acoustic_env=env)
			if self.world.state.outside_scene == "rain_window":
				self.audio.play_ambient_bed(
					"soft_rain",
					position=ROOM_SPOTS["window_sill"][0],
					acoustic_env="room_reverb",
					gain_scale=0.45,
				)
			elif self.world.state.pc_heat_warm:
				self.audio.play_ambient_bed(
					"fountain_water",
					position=ROOM_SPOTS["pc_vent"][0],
					acoustic_env="intimate",
					gain_scale=0.25,
				)
			if away:
				remain = max(1, int(round((self.life.wander_until_ts - now) / 60.0)))
				text = _("你靜靜聽了一下房間：屋子裡安安靜靜的，沒有任何貓咪的聲音——{name}目前溜出門在「{dest}」附近遊蕩，大約 {min} 分鐘後回家。").format(
					name=self.profile.name,
					dest=self.life.wander_destination or _("附近街角"),
					min=remain,
				)
			else:
				text = self.world.describe_room_snapshot(self.profile.name, spot, now)
			decor_desc = describe_room_by_placed_decor(
				self.world.state.placed_decor,
				ROOM_DECOR_SLOTS,
				DECOR_CATALOG,
				rng=self.rng,
			)
			_cond, window_desc = self.live_weather.describe_window_now(
				hour=self.personality.hour_provider(),
				fallback_weather_mode=self.profile.preferences.weather_mode,
				now_ts=now,
			)
			text = f"{text} {decor_desc} {window_desc}"
			cur_act = self.brain.get_current_activity_label()
			if cur_act:
				text = f"{text} {_('當下動態：{act}。').format(act=cur_act)}"
			self._speak(text, force=True)
			return {"narration": text, "spot": spot, "window_condition": _cond}

	def tidy_room(self) -> Dict[str, object]:
		"""動手整理房間：扶起推倒的杯子、幫水碗補水、更換抓花的貓抓板。"""
		return care_service.tidy_all(self)

	def groom_body(self) -> Dict[str, object]:
		"""一鍵幫貓咪打理身體：梳毛、剪指甲、刷牙、洗澡，只做該做的。"""
		return care_service.groom_body(self)

	def health_check(self) -> Dict[str, object]:
		"""摸肚子量體重的健康檢查。"""
		return care_service.health_check(self)

	def read_care_checklist(self) -> Dict[str, object]:
		"""念出今天的照顧待辦與已完成事項。"""
		return care_service.read_care_checklist(self)

	def execute_pet_action(self, action_id: str) -> Dict[str, object]:
		"""執行「摸貓貓」視窗裡的某一種撫摸，並追蹤完美順毛連段。"""
		return care_service.execute_pet_action(self, action_id)

	def get_pet_menu_items(self) -> List[Tuple[str, str]]:
		"""取得「摸貓貓」視窗的六種撫摸選項。"""
		return care_service.get_pet_menu_items(self)

	def get_pet_hint(self) -> str:
		"""取得「摸貓貓」視窗上方的連段提示。"""
		return care_service.get_pet_hint(self)

	def respond_knead(self) -> Dict[str, object]:
		"""回應貓咪跳上腿踩奶討摸的互動。"""
		return care_service.respond_knead(self)

	def read_memories(self) -> str:
		"""念出你們從領養到現在的永久成長回憶錄與重要里程碑。"""
		with self._lock:
			text = self.personality.get_memories_text()
			self._speak(text, force=True)
			return text

	def nose_boop(self) -> Dict[str, object]:
		"""跟貓咪碰碰鼻子或親額頭：高親密度時在耳機正中央播出貼耳幸福呼嚕。"""
		with self._lock:
			now = self.clock()
			self.brain.on_user_interaction("boop", self.personality.hour_provider(), now)
			self.brain.observe_stimulus("boop", now_ts=now)
			res = self.personality.handle_nose_boop(now)
			self._play_outcome_audio(res, urgent=True)
			self._speak(str(res.get("narration") or ""), force=True)
			self.save_state()
			return res

	def whisper_to_cat(self, message: str) -> Dict[str, object]:
		"""軟萌情緒樹洞：把心裡話輕聲告訴貓咪，牠會依情緒安慰、歡呼或翻肚給你摸。"""
		with self._lock:
			now = self.clock()
			self.brain.on_user_interaction("whisper", self.personality.hour_provider(), now)
			self.brain.observe_stimulus("whisper", now_ts=now)
			res = self.personality.handle_whisper_message(message, now)
			self._play_outcome_audio(res, urgent=True)
			if res.get("tone") == "comfort":
				self.audio.play_ambient_bed(
					"purr_soft",
					position=(0.0, 0.2),
					voice_pitch=self.profile.effective_voice_pitch,
					acoustic_env="intimate",
					gain_scale=0.45,
				)
			self._speak(str(res.get("narration") or ""), force=True)
			self.save_state()
			return res

	def say_good_night(self) -> Dict[str, object]:
		"""睡前跟貓咪說晚安：發出踩被窩與漸柔呼嚕聲，溫柔幫你收尾今天。"""
		with self._lock:
			res = self.personality.handle_good_night(self.clock())
			self._play_outcome_audio(res, urgent=True)
			self.audio.play_ambient_bed(
				"purr_soft",
				position=(0.0, 0.2),
				voice_pitch=self.profile.effective_voice_pitch,
				acoustic_env="intimate",
				gain_scale=0.42,
			)
			self._speak(str(res.get("narration") or ""), force=True)
			self.save_state()
			return res

	def cycle_accessory(self) -> str:
		"""幫貓咪更換身上已從商店買回來的可愛配飾；還沒買過時提示去商店挑選。"""
		with self._lock:
			owned = [
				aid for aid in ACCESSORY_IDS
				if aid != "none" and aid in self.economy.state.owned_accessories
			]
			if not owned:
				msg = _("還沒在商店買過配飾喔！存夠金幣去「房間商店」挑一個給{name}戴吧。").format(
					name=self.profile.name,
				)
				self._speak(msg, force=True)
				return "none"

			allowed = ["none"] + owned
			current = self.profile.preferences.accessory
			idx = allowed.index(current) if current in allowed else 0
			next_acc = allowed[(idx + 1) % len(allowed)]
			self.profile.preferences.accessory = next_acc
			label, cue = ACCESSORY_CATALOG[next_acc]
			pos = (self.personality.state.room_x, self.personality.state.room_y)
			env = SPOT_ACOUSTICS.get(self.personality.state.current_spot, "intimate")
			if cue is not None:
				self.audio.play(cue, position=pos, urgent=True, acoustic_env=env, gain_scale=0.65)
			else:
				self.audio.play(
					"nuzzle_purr",
					position=pos,
					voice_pitch=self.profile.effective_voice_pitch,
					urgent=True,
					acoustic_env=env,
				)
			self._speak(_("已幫{name}換上：{label}。").format(name=self.profile.name, label=label), force=True)
			self.save_state()
			return next_acc

	def _build_living_event_weights(self) -> Dict[str, float]:
		"""依這隻貓的個性、小習慣與貪吃／好動程度，為 8 大類生活事件算出個人偏好權重。"""
		s = self.personality.state
		weights: Dict[str, float] = {
			"clumsy_cute": 1.0,
			"affection_clingy": 1.0,
			"window_outside": 1.0,
			"pc_desk_life": 1.0,
			"food_water_daily": 1.0,
			"play_explore": 1.0,
			"nap_dream": 1.0,
			"weather_time_mood": 1.0,
		}
		if s.clingy >= 62:
			weights["affection_clingy"] += 0.75
		if s.playful >= 65:
			weights["play_explore"] += 0.75
			weights["clumsy_cute"] += 0.35
		if self.profile.gluttony >= 68:
			weights["food_water_daily"] += 0.85
		if self.profile.boldness >= 68:
			weights["window_outside"] += 0.65
			weights["play_explore"] += 0.35
		elif self.profile.boldness <= 42:
			weights["nap_dream"] += 0.65
			weights["window_outside"] = max(0.4, weights["window_outside"] - 0.25)
		if s.tsundere >= 65:
			weights["window_outside"] += 0.35
			weights["affection_clingy"] = max(0.45, weights["affection_clingy"] - 0.30)

		for cat in self.profile.habit_spec.preferred_living_categories:
			if cat in weights:
				weights[cat] += 0.75
		return weights

	def trigger_living_event(
		self,
		preferred_category: Optional[str] = None,
		now_ts: Optional[float] = None,
		speak_via_ambient: bool = False,
	) -> Dict[str, object]:
		"""從 120 個真實貓咪生活事件庫抽出最適合此刻且不重複的可愛日常切片演出。"""
		with self._lock:
			now = self.clock() if now_ts is None else now_ts
			s = self.personality.state
			phase = self.personality.get_circadian_phase()
			weather = self.personality.get_effective_weather(self.profile.preferences.weather_mode)
			ev = self.living_events.select_event(
				phase=phase,
				weather=weather,
				energy=s.energy,
				pc_heat_warm=self.world.state.pc_heat_warm,
				preferred_category=preferred_category,
				rng=self.rng,
				category_weights=None if preferred_category else self._build_living_event_weights(),
				favorite_spot=None if preferred_category else self.profile.favorite_spot,
			)
			self.world.on_cat_visited_spot(ev.target_spot, weather, now)
			old_pos, new_pos = self.personality.move_to_spot(ev.target_spot)
			acoustic_env = SPOT_ACOUSTICS.get(ev.target_spot, "intimate")
			pitch = self.profile.effective_voice_pitch
			audible = (not speak_via_ambient) or self._is_cat_audible("normal")

			if audible:
				if ev.move_cue and old_pos != new_pos:
					self.audio.play_moving(
						ev.move_cue,
						old_pos,
						new_pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
					)
					self._play_accessory_accent(new_pos, acoustic_env)

				self.audio.play(
					ev.cue,
					position=new_pos,
					voice_pitch=pitch,
					acoustic_env=acoustic_env,
					passive=speak_via_ambient,
					source=f"living:{ev.event_id}",
				)
				if ev.followup_cue:
					self.audio.play(
						ev.followup_cue,
						position=new_pos,
						voice_pitch=pitch,
						acoustic_env=acoustic_env,
						passive=speak_via_ambient,
						source=f"living:{ev.event_id}:followup",
					)

			s.mood = max(0, min(100, s.mood + ev.mood_delta))
			s.affinity = max(0, min(100, s.affinity + ev.affinity_delta))
			msg = ev.narration.format(name=self.profile.name)
			self.world.state.last_cat_action_summary = msg
			if audible:
				if speak_via_ambient:
					self._speak_ambient(msg)
				else:
					self._speak(msg)
			self.mark_dirty()
			return {
				"event": "living_event",
				"event_id": ev.event_id,
				"category": ev.category,
				"target_spot": ev.target_spot,
				"cue": ev.cue,
				"audible": audible,
				"narration": msg,
			}

	def trigger_air_hunter(self) -> Dict[str, object]:
		"""觸發「空氣獵人抓飛蛾」3D 追逐小劇場。"""
		with self._lock:
			ev = self.chaos.create_air_hunter_event(self.profile.name, self.personality.state.current_spot)
			old_pos, chase_pos = ev["start_pos"], ev["pos"]
			pitch = self.profile.effective_voice_pitch
			self.audio.play("chirp_ekekek", position=chase_pos, voice_pitch=pitch, acoustic_env="room_reverb")  # type: ignore[arg-type]
			self.audio.play_moving("paw_dash", old_pos, chase_pos, voice_pitch=pitch)  # type: ignore[arg-type]
			self.personality.move_to_spot("desk_left")
			self.audio.play("jump_desk", position=ev["followup_pos"], voice_pitch=pitch)  # type: ignore[arg-type]
			self._speak(str(ev["narration"]))
			return {"event": "air_hunter", **ev}

	def trigger_window_rival(self) -> Dict[str, object]:
		"""觸發「窗台跟鄰居野貓對罵」雙耳遠近劇場。"""
		with self._lock:
			ev = self.chaos.create_window_rival_event(self.profile.name, self.personality.state.current_spot)
			pitch = self.profile.effective_voice_pitch
			# 先播遠處不同音高的鄰居貓叫，再讓自家貓衝上窗台低吼趕走對方
			self.audio.play(
				str(ev["rival_cue"]),
				position=ev["rival_pos"],  # type: ignore[arg-type]
				voice_pitch=1.18 if pitch <= 1.05 else 0.85,
				acoustic_env="room_reverb",
				passive=True,
				source="window_rival",
			)
			old_pos, win_pos = self.personality.move_to_spot("window_sill")
			self.audio.play_moving("paw_dash", old_pos, win_pos, voice_pitch=pitch)
			self.audio.play("tug_growl", position=win_pos, voice_pitch=pitch, acoustic_env="room_reverb")
			self.audio.play("hiss_nip", position=win_pos, voice_pitch=pitch, acoustic_env="room_reverb")
			self._speak(str(ev["narration"]))
			return {"event": "window_rival_drama", **ev}

	def create_cuddle_session(self) -> CuddleRhythmSession:
		"""建立抱進懷裡跟呼吸節奏順毛放鬆的互動。"""
		with self._lock:
			self.personality.move_to_spot("lap")
			return CuddleRhythmSession(
				cat_name=self.profile.name,
				voice_pitch=self.profile.effective_voice_pitch,
				clock=self.clock,
			)

	def finish_cuddle_session(self, session: CuddleRhythmSession) -> str:
		"""結束懷裡順毛：如果成功哄睡了，紀錄里程碑並進入軟綿綿黏人狀態。"""
		with self._lock:
			now = self.clock()
			if session.asleep:
				self.personality.state.affinity = min(100, self.personality.state.affinity + 8)
				self.personality.state.mood = min(100, self.personality.state.mood + 15)
				self.personality.set_emotional_state("cozy", 300.0, now)
				self.personality.record_milestone("first_cuddle_sleep")
				self.personality.rotate_sleep_pose()
			self.save_state()
			summary = session.get_summary()
			self._speak(summary, force=True)
			return summary

	def get_trick_menu_items(self) -> List[Tuple[str, str]]:
		"""列出所有可以教牠或讓牠表演的才藝清單與熟練度。"""
		with self._lock:
			mastery = self.personality.state.trick_mastery
			items: List[Tuple[str, str]] = []
			for trick_id, spec in TRICK_CATALOG.items():
				pct = mastery.get(trick_id, 0)
				if pct >= 100:
					status = _("（已學會！按 Enter 表演）")
				elif pct > 0:
					status = _("（練習中 {pct}%）").format(pct=pct)
				else:
					status = _("（還沒學過）")
				items.append((trick_id, f"{spec.name} {status} — {spec.description}"))
			return items

	def train_or_perform_trick(self, trick_id: str) -> Dict[str, object]:
		"""訓練或請貓咪表演才藝。"""
		with self._lock:
			result = self.personality.handle_trick_training(trick_id, self.clock())
			if result.get("outcome") == "mastered_trick":
				self.personality.record_milestone("first_trick")
			self._play_outcome_audio(result, urgent=True)
			self._speak(str(result.get("narration") or ""), force=True)
			self.save_state()
			return result

	def trigger_spontaneous_hide_seek(self) -> Dict[str, object]:
		"""讓貓咪自己先跑去躲起來，並置頂在互動面板裡等你去抓牠。"""
		with self._lock:
			session = HideAndSeekSession(
				cat_name=self.profile.name,
				voice_pitch=self.profile.effective_voice_pitch,
				rng=self.rng,
			)
			self.personality.state.pending_hide_seek_spot = session.target.spot_id
			old_pos, hide_pos = self.personality.move_to_spot(session.target.spot_id)
			self.audio.play_moving(
				"paw_dash",
				old_pos,
				hide_pos,
				voice_pitch=self.profile.effective_voice_pitch,
				acoustic_env=session.target.acoustic_env,
			)
			msg = _("{name}偷偷跑去躲起來了！打開互動面板就能聽音找牠。").format(name=self.profile.name)
			self._speak(msg)
			self.mark_dirty()
			return {"event": "hide_seek_invite", "spot": session.target.spot_id, "narration": msg}

	def create_hide_seek_session(self) -> HideAndSeekSession:
		"""建立一局 3D 聽音躲貓貓遊戲；若貓咪剛才主動躲起來了，就用那個藏身點。"""
		with self._lock:
			pending_spot = self.personality.state.pending_hide_seek_spot
			return HideAndSeekSession(
				cat_name=self.profile.name,
				voice_pitch=self.profile.effective_voice_pitch,
				target_spot=pending_spot,
				rng=self.rng,
			)

	def finish_hide_seek_session(self, session: HideAndSeekSession) -> str:
		"""結束躲貓貓遊戲，清除待找狀態並在找到牠時加親密度與興奮情緒。"""
		with self._lock:
			now = self.clock()
			self.personality.state.pending_hide_seek_spot = None
			if session.found:
				self.personality.record_diary("hide_seek_wins", 1)
				self.personality.state.affinity = min(100, self.personality.state.affinity + 5)
				self.personality.state.mood = min(100, self.personality.state.mood + 12)
				self.personality.set_emotional_state("excited", 300.0, now)
				self.personality.move_to_spot("lap")
				self.personality.record_milestone("first_hide_seek")
				coins = self.economy.reward_daily_care(
					"game_hide_seek",
					self.personality.date_provider(),
					6,
				)
				self.save_state()
				msg = _("找到牠啦！{name}玩躲貓貓玩得超開心！").format(name=self.profile.name)
				if coins > 0:
					msg += _("（今日首勝 +{coins} 金幣）").format(coins=coins)
				return msg
			self.save_state()
			return _("這局躲貓貓結束了，下次再來挑戰！")

	def check_special_occasion(self) -> Optional[Dict[str, object]]:
		"""檢查今天是不是生日、特別節日或週五晚上，給予特別迎接與祝福。"""
		with self._lock:
			res = self.personality.check_special_occasion(
				owner_birthday=self.profile.preferences.owner_birthday,
			)
			if res is None:
				return None
			self._play_outcome_audio(res, urgent=True)
			self._speak(str(res.get("narration") or ""), force=True)
			self.save_state()
			return res

	def read_brain_habits(self) -> str:
		"""念出貓咪先天個性底色、神經貓腦目前的情緒餘韻與學到的互動習慣。"""
		with self._lock:
			innate = _("天生個性：{sig}；小習慣：{habit}。").format(
				sig=self.personality.get_personality_signature(),
				habit=self.profile.quirky_habit,
			)
			text = innate + self.brain.describe_learned_habits(self.profile.name, self.clock())
			self._speak(text, force=True)
			return text

	def cycle_ambient_narration_mode(self) -> str:
		"""切換背景生活演戲模式：純聲音演戲（預設最像真貓）或背景也唸短故事旁白。"""
		return self._cycle_pref_option(
			"ambient_narration_mode",
			AMBIENT_NARRATION_MODES,
			AMBIENT_NARRATION_LABELS,
			_("背景演戲模式已切到：{label}。"),
		)

	def toggle_door_mode(self) -> str:
		"""切換次要視窗房門模式：留門縫（貓想你可進房）或關上房門（免打擾只留重大通知）。"""
		with self._lock:
			cur = self.profile.preferences.door_mode
			next_mode = "closed" if cur == "ajar" else "ajar"
			self.profile.preferences.door_mode = next_mode
			self.save_state()
			label = DOOR_MODE_LABELS.get(next_mode, next_mode)
			self._speak(_("房門模式已切到：{label}。").format(label=label), force=True)
			return next_mode

	def toggle_room_isolation(self) -> bool:
		"""切換跨房隔音模式：開啟時人在其他視窗不會一直聽到主房間聲音。"""
		with self._lock:
			next_val = not self.profile.preferences.room_isolation_enabled
			self.profile.preferences.room_isolation_enabled = next_val
			self.save_state()
			msg = (
				_("已開啟跨房隔音：切換到其他視窗工作時不會被主房間聲音打擾。")
				if next_val
				else _("已關閉跨房隔音：在任何視窗都能隨時聽見貓咪在主房間的動靜。")
			)
			self._speak(msg, force=True)
			return next_val

	def scan_main_room(self) -> List[Dict[str, object]]:
		"""依由左至右 3D 方位依序播放目前已解鎖區域格點的裝飾音效，並報讀房間擺設現況。"""
		with self._lock:
			s = self.personality.state
			allowed_slots = self.economy.get_unlocked_slot_ids()
			entries = self.world.scan_main_room(
				self.profile.name,
				s.current_spot,
				allowed_slots=allowed_slots,
			)
			pitch = self.profile.effective_voice_pitch
			parts: List[str] = []
			for entry in entries:
				self.audio.play(
					str(entry["cue"]),
					position=entry["pos"],  # type: ignore[arg-type]
					voice_pitch=pitch,
					acoustic_env=str(entry["acoustic_env"]),
					gain_scale=0.68,
				)
				cat_tag = _("（{name}正在這附近）").format(name=self.profile.name) if entry["cat_nearby"] else ""
				parts.append(f"{entry['slot_label']}：{entry['decor_name']}{cat_tag}")
			if self.world.state.cat_room_id != "desktop_home":
				parts.append(_("{name}現在串門子到「{room}」陪你。").format(
					name=self.profile.name,
					room=ROOM_LABELS.get(self.world.state.cat_room_id, _("你的視窗")),
				))
			zone_cnt = len([z for z in ROOM_ZONE_ORDER if self.economy.is_zone_unlocked(z)])
			summary = _("主房間掃描完成（共 {zones} 區 {slots} 格）— ").format(
				zones=zone_cnt,
				slots=len(entries),
			) + "；".join(parts)
			self._speak(summary, force=True)
			return entries

	def get_decor_menu_data(self) -> Dict[str, object]:
		"""取得目前已擴建區域的格點現況與所有裝飾物件的擁有狀態。"""
		with self._lock:
			allowed_slots = self.economy.get_unlocked_slot_ids()
			slots: List[Tuple[str, str, str]] = []
			for slot_id in allowed_slots:
				if slot_id not in ROOM_DECOR_SLOTS:
					continue
				slot_label, _pos = ROOM_DECOR_SLOTS[slot_id]
				did = self.world.state.placed_decor.get(slot_id, "")
				d_name = DECOR_CATALOG[did].name if did in DECOR_CATALOG else _("空著的角落")
				slots.append((slot_id, slot_label, d_name))

			decors: List[Tuple[str, str, str, bool]] = []
			for did, spec in DECOR_CATALOG.items():
				owned = did in self.economy.state.owned_decors
				meta = DECOR_SHOP_META.get(did)
				if not owned and meta and meta[0] > 0:
					desc = _("{desc}（商店 {price} 金幣，舒適 +{comfort}）").format(
						desc=spec.description,
						price=meta[0],
						comfort=meta[1],
					)
				else:
					desc = spec.description
				decors.append((did, spec.name, desc, owned))
			return {"slots": slots, "decors": decors}

	def place_room_decor(self, slot_id: str, decor_id: str) -> Dict[str, object]:
		"""在主房間已解鎖格點擺放或撤下已擁有的裝飾物件，並從該格點 3D 座標試聽一聲確認。"""
		with self._lock:
			allowed_slots = self.economy.get_unlocked_slot_ids()
			ok = self.world.place_decor(
				slot_id,
				decor_id,
				allowed_slots=allowed_slots,
				allowed_decors=self.economy.state.owned_decors,
			)
			slot_label, pos = ROOM_DECOR_SLOTS.get(slot_id, (_("角落"), (0.0, 0.5)))
			if not ok:
				msg = _("這個裝飾還沒在商店購買，或這個房間區域還沒擴建喔。")
				self._speak(msg, force=True)
				return {"ok": False, "narration": msg}

			if not decor_id:
				self.audio.play("paw_steps", position=pos, acoustic_env="room_reverb", urgent=True)
				msg = _("已把「{slot}」清出來變成空位。").format(slot=slot_label)
			else:
				spec = DECOR_CATALOG[decor_id]
				self.audio.play(
					spec.cue,
					position=pos,
					voice_pitch=self.profile.effective_voice_pitch,
					acoustic_env=spec.acoustic_env,
					urgent=True,
				)
				msg = _("已把「{item}」擺進主房間的「{slot}」！").format(item=spec.name, slot=slot_label)
			self.save_state()
			self._speak(msg, force=True)
			return {"ok": True, "slot_id": slot_id, "decor_id": decor_id, "narration": msg}

	def get_shop_wallet_report(self) -> str:
		"""報讀目前的金幣餘額、房間規模、舒適度與今日各項收入明細。"""
		return shop_service.get_wallet_report(self)

	def use_consumable(self, item_id: str) -> Dict[str, object]:
		"""使用 1 份背包裡的美味消耗品或替換貓抓板，產生真實即時效果。"""
		return shop_service.use_consumable(self, item_id)

	def get_shop_menu_items(self) -> List[Tuple[str, str]]:
		"""產生「房間商店」分頁清單，依五大分類整齊排列。"""
		return shop_service.get_shop_menu_items(self)

	def execute_shop_action(self, action_id: str) -> Dict[str, object]:
		"""執行商店查詢、房間擴建、家具／配飾買斷、設備升級與消耗品買用。"""
		return shop_service.execute_shop_action(self, action_id)

	def apply_companion_preset(self, preset_id: str, speak: bool = True) -> str:
		"""套用三套常駐陪伴場景之一（極簡陪工／日常陪伴／黏人互動），一次調好全部防打擾參數。"""
		if preset_id not in COMPANION_PRESET_CONFIGS:
			preset_id = "daily_cozy"
		with self._lock:
			cfg = COMPANION_PRESET_CONFIGS[preset_id]
			prefs = self.profile.preferences
			prefs.companion_preset = preset_id
			prefs.presence_level = str(cfg["presence_level"])
			prefs.master_volume = float(cfg["master_volume"])  # type: ignore[arg-type]
			prefs.ducking_ratio = float(cfg["ducking_ratio"])  # type: ignore[arg-type]
			prefs.keyboard_mischief_enabled = bool(cfg["keyboard_mischief_enabled"])
			prefs.midnight_zoomies_enabled = bool(cfg["midnight_zoomies_enabled"])
			prefs.room_isolation_enabled = bool(cfg["room_isolation_enabled"])
			prefs.door_mode = str(cfg["door_mode"])
			prefs.ambient_narration_mode = str(cfg["ambient_narration_mode"])
			prefs.meeting_auto_mute = bool(cfg["meeting_auto_mute"])
			prefs.passive_vocal_cooldown_sec = float(cfg["passive_vocal_cooldown_sec"])  # type: ignore[arg-type]

			self.audio.set_volume(prefs.master_volume)
			self.audio.set_ducking_ratio(prefs.ducking_ratio)
			self.audio.set_passive_vocal_cooldown(prefs.passive_vocal_cooldown_sec)

			now = self.clock()
			newbie_mult = 1.35 if self._is_newbie_grace_active(now) else 1.0
			self._next_ambient_ts = now + self.personality.compute_next_ambient_delay_sec(
				self.context.is_user_actively_typing(now),
				presence_level=prefs.presence_level,
			) * newbie_mult
			self._next_brain_arc_ts = now + self._compute_next_brain_delay()
			self._next_visit_check_ts = now + self.rng.uniform(45.0, 90.0) * newbie_mult
			self.save_state()
			self._log_event(
				"INTERACT",
				"apply_companion_preset",
				f"切換常駐陪伴場景：{preset_id}",
				preset=preset_id,
				presence=prefs.presence_level,
				door=prefs.door_mode,
				vocal_cd=prefs.passive_vocal_cooldown_sec,
			)
			if speak:
				label = COMPANION_PRESET_LABELS.get(preset_id, preset_id)
				self._speak(_("常駐陪伴場景已切換為：{label}。").format(label=label), force=True)
			return preset_id

	def cycle_companion_preset(self) -> str:
		"""循環切換極簡陪工、日常陪伴與黏人互動三套常駐場景。"""
		with self._lock:
			cur = self.profile.preferences.companion_preset
			idx = COMPANION_PRESETS.index(cur) if cur in COMPANION_PRESETS else 1
			next_preset = COMPANION_PRESETS[(idx + 1) % len(COMPANION_PRESETS)]
		return self.apply_companion_preset(next_preset, speak=True)

	def toggle_meeting_auto_mute(self) -> bool:
		"""切換開會、語音通話或螢幕錄音時的自動靜音保護。"""
		with self._lock:
			next_val = not self.profile.preferences.meeting_auto_mute
			self.profile.preferences.meeting_auto_mute = next_val
			if next_val and self.context.meeting_quiet:
				self.audio.stop_all()
			self.save_state()
			msg = (
				_("已開啟會議／通話自動靜音：開 Zoom、Meet、Teams 或錄音時貓咪會完全安靜。")
				if next_val
				else _("已關閉會議／通話自動靜音。")
			)
			self._speak(msg, force=True)
			return next_val

	def get_available_output_devices(self) -> List[Tuple[str, str]]:
		"""列舉系統可用的音訊輸出裝置，讓設定面板挑選貓咪專屬耳機或喇叭。"""
		return get_available_output_devices()

	def apply_settings(
		self,
		master_volume: float,
		ducking_ratio: float,
		presence_level: str,
		weather_mode: str,
		narration_enabled: bool,
		keyboard_mischief_enabled: bool,
		midnight_zoomies_enabled: bool,
		owner_birthday: str,
		custom_sounds_dir: str,
		ambient_narration_mode: Optional[str] = None,
		room_isolation_enabled: Optional[bool] = None,
		door_mode: Optional[str] = None,
		companion_preset: Optional[str] = None,
		meeting_auto_mute: Optional[bool] = None,
		output_device: Optional[str] = None,
		passive_vocal_cooldown_sec: Optional[float] = None,
		overlay_size: Optional[str] = None,
		overlay_theme: Optional[str] = None,
		overlay_caption: Optional[bool] = None,
	) -> None:
		"""從 NVDA 設定面板套用所有個人化調整並立刻生效，完全免重開。"""
		with self._lock:
			prefs = self.profile.preferences
			prefs.master_volume = max(0.0, min(1.0, float(master_volume)))
			prefs.ducking_ratio = max(0.1, min(1.0, float(ducking_ratio)))
			if presence_level in PRESENCE_LEVELS:
				prefs.presence_level = presence_level
			if weather_mode in WEATHER_MODES:
				prefs.weather_mode = weather_mode
			if ambient_narration_mode in AMBIENT_NARRATION_MODES:
				prefs.ambient_narration_mode = ambient_narration_mode
			if room_isolation_enabled is not None:
				prefs.room_isolation_enabled = bool(room_isolation_enabled)
			if door_mode in DOOR_MODES:
				prefs.door_mode = door_mode
			if companion_preset in COMPANION_PRESETS or companion_preset == "custom":
				prefs.companion_preset = companion_preset
			if meeting_auto_mute is not None:
				prefs.meeting_auto_mute = bool(meeting_auto_mute)
			if output_device is not None:
				prefs.output_device = str(output_device).strip()
			if passive_vocal_cooldown_sec is not None:
				prefs.passive_vocal_cooldown_sec = max(0.0, min(300.0, float(passive_vocal_cooldown_sec)))
			if overlay_size in OVERLAY_SIZES:
				prefs.overlay_size = overlay_size
			if overlay_theme in OVERLAY_THEMES:
				prefs.overlay_theme = overlay_theme
			if overlay_caption is not None:
				prefs.overlay_caption = bool(overlay_caption)
			prefs.narration_enabled = bool(narration_enabled)
			prefs.keyboard_mischief_enabled = bool(keyboard_mischief_enabled)
			prefs.midnight_zoomies_enabled = bool(midnight_zoomies_enabled)
			prefs.owner_birthday = normalize_birthday_str(owner_birthday)
			prefs.custom_sounds_dir = (custom_sounds_dir or "").strip()

			self.audio.set_volume(prefs.master_volume)
			self.audio.set_ducking_ratio(prefs.ducking_ratio)
			self.audio.set_custom_sounds_dir(prefs.custom_sounds_dir)
			self.audio.set_output_device(prefs.output_device)
			self.audio.set_passive_vocal_cooldown(prefs.passive_vocal_cooldown_sec)
			if self._is_meeting_muted():
				self.audio.stop_all()
			if self._visual_config_callback is not None:
				try:
					self._visual_config_callback(
						prefs.overlay_size,
						prefs.overlay_theme,
						prefs.overlay_caption,
					)
				except Exception:
					pass
			# 同步全域偏好設定（音量、避讓、視覺、旁白）到家裡每一隻貓
			for slot in self._cat_roster:
				if slot["profile"] is not self.profile:
					slot["profile"].preferences = copy.deepcopy(prefs)
			self.save_state()
			self._log_event(
				"INTERACT",
				"apply_settings",
				"套用 NVDA 電子貓設定面板變更",
				preset=prefs.companion_preset,
				volume=prefs.master_volume,
				ducking=prefs.ducking_ratio,
				presence=prefs.presence_level,
				meeting_mute=prefs.meeting_auto_mute,
				vocal_cd=prefs.passive_vocal_cooldown_sec,
				output_device=prefs.output_device or "NVDA_DEFAULT",
			)

	def rename_cat(self, new_name: str) -> str:
		"""幫貓咪改一個新名字並立刻存檔。"""
		with self._lock:
			clean = (new_name or "").strip()
			if not clean:
				return self.profile.name
			self.profile.name = clean
			self.save_state()
			self._speak(_("已幫貓咪改名叫「{name}」。").format(name=clean), force=True)
			return clean

	def get_panel_summary(self) -> str:
		"""產生互動面板上方的一行即時狀態摘要。"""
		return menu_builder.build_panel_summary(self)

	def get_menu_actions(self, tab: str = "daily") -> List[Tuple[str, str]]:
		"""產生防迷路三分頁清單：日常逗貓／房間商店／生活與設定。"""
		return menu_builder.build_menu_actions(self, tab=tab)

	def execute_menu_action(self, action_id: str) -> Dict[str, object]:
		"""執行互動清單選取的項目，完整記下執行結果並回報面板控制旗標。"""
		res = menu_builder.dispatch_menu_action(self, action_id)
		self._log_event(
			"INTERACT",
			"menu_action",
			str(res.get("narration") or f"執行面板動作：{action_id}"),
			action_id=action_id,
			outcome=res.get("outcome", ""),
		)
		return res

	def read_recent_event_log(self, count: int = 8) -> str:
		"""報讀最近發生的電子貓事件與播音紀錄摘要，不用去翻系統紀錄就能立刻查原因。"""
		summaries = self.event_logger.get_recent_summaries(limit=max(1, int(count)))
		if not summaries:
			msg = _("目前還沒有任何紀錄。")
		else:
			msg = _("最近 {cnt} 筆事件紀錄：").format(cnt=len(summaries)) + "；".join(summaries)
		self._speak(msg, force=True)
		return msg

	def open_event_log_file(self, launch: bool = True) -> Dict[str, object]:
		"""將暫存與雜訊統計全部寫入硬碟並開啟完整電子貓事件紀錄檔。"""
		self.event_logger.flush()
		path = self.event_logger.log_path
		if not os.path.exists(path):
			self.event_logger.log("SYSTEM", "log_opened", "建立並開啟電子貓事件紀錄檔")
			self.event_logger.flush()
		opened = False
		if launch:
			try:
				os.startfile(path)  # type: ignore[attr-defined]
				opened = True
			except Exception as err:
				self._log_event("ERROR", "open_log_failed", f"開啟紀錄檔失敗：{err}", path=path)
		msg = _("已開啟電子貓完整事件紀錄檔：{path}").format(path=path) if opened else _("電子貓完整事件紀錄檔位於：{path}").format(path=path)
		self._speak(msg, force=True)
		return {"opened": opened, "path": path, "narration": msg}

	def _init_cat_roster(
		self,
		raw_cats_list: Any,
		raw_active_idx: Any,
		hour_provider: Optional[Callable[[], int]],
		date_provider: Optional[Callable[[], str]],
	) -> None:
		"""初始化多貓家庭名冊，嚴格執行「1 個房間區域最多 1 隻貓」上限並清理舊空殼雙貓狀態。"""
		max_cats = self.get_max_cat_slots()
		shared_prefs = copy.deepcopy(self.profile.preferences)
		slot_0: Dict[str, Any] = {
			"profile": self.profile,
			"personality": self.personality,
			"brain": self.brain,
			"life": self.life,
		}
		roster: List[Dict[str, Any]] = []
		if isinstance(raw_cats_list, list) and len(raw_cats_list) >= 2:
			for entry in raw_cats_list[:max_cats]:
				if not isinstance(entry, dict) or not isinstance(entry.get("profile"), dict):
					continue
				prof = CatProfile.from_dict(entry["profile"])
				prof.preferences = copy.deepcopy(shared_prefs)
				st_raw = entry.get("state")
				st = PersonalityState.from_dict(st_raw, prof) if isinstance(st_raw, dict) else None
				pers = PersonalityEngine(
					profile=prof,
					state=st,
					rng=self.rng,
					clock=self.clock,
					hour_provider=hour_provider,
					date_provider=date_provider,
				)
				br_raw = entry.get("brain")
				br = CatBrain(state_dict=br_raw if isinstance(br_raw, dict) else None, rng=self.rng, clock=self.clock, profile=prof)
				lf = LifeFeaturesState.from_dict(entry.get("life") if isinstance(entry.get("life"), dict) else None)
				roster.append({"profile": prof, "personality": pers, "brain": br, "life": lf})
		if not roster:
			roster = [slot_0]

		# 只有 1 個房間區域時，絕對禁止存在複數貓咪（連舊存檔空殼 second_cat 也一併清除）
		if max_cats < 2:
			for slot in roster:
				slot["life"].second_cat.adopted = False
				slot["life"].second_cat.name = ""

		self._cat_roster = roster
		try:
			idx = int(raw_active_idx)
		except (TypeError, ValueError):
			idx = 0
		self._active_cat_index = max(0, min(len(self._cat_roster) - 1, idx))
		self._bind_active_cat()

	def _bind_active_cat(self) -> None:
		"""將總控制器的 profile／personality／brain／life 指向目前選中的貓咪。"""
		slot = self._cat_roster[self._active_cat_index]
		self.profile = slot["profile"]
		self.personality = slot["personality"]
		self.brain = slot["brain"]
		self.life = slot["life"]

	def get_max_cat_slots(self) -> int:
		"""回傳目前房間區域數量允許的貓咪上限（每擴增 1 個區域才能多養 1 隻貓）。"""
		return max(1, len([z for z in ROOM_ZONE_ORDER if self.economy.is_zone_unlocked(z)]))

	def get_cat_count(self) -> int:
		"""回傳目前家裡實際領養的貓咪總數。"""
		return len(self._cat_roster)

	def can_adopt_additional_cat(self) -> Tuple[bool, str]:
		"""嚴格檢查是否可多領養一隻新貓：必須先擴增房間區域，且目前貓咪已完成新家適應。"""
		max_cats = self.get_max_cat_slots()
		cur_count = len(self._cat_roster)
		if cur_count >= max_cats:
			return False, _("目前房間只有 {zones} 區，最多只能養 {zones} 隻貓。先去商店擴增下一個房間區域，才能多領養一隻新貓咪！").format(
				zones=max_cats,
			)
		if self.life.new_home.active and not self.life.new_home.graduated:
			return False, _("{name}還在適應新家（信任 {pct}%），等牠完全安心了再帶新室友回家吧！").format(
				name=self.profile.name,
				pct=self.life.new_home.trust_score,
			)
		return True, ""

	def adopt_additional_cat(self, name: str = "") -> Dict[str, object]:
		"""擴增區域後領養第 2、3、... 隻完整貓咪，擁有與第一隻完全相同的所有功能。"""
		with self._lock:
			max_cats = self.get_max_cat_slots()
			ok, reason = self.can_adopt_additional_cat()
			if not ok:
				self._speak(reason, force=True)
				return {
					"adopted_now": False,
					"blocked_by_gate": True,
					"max_cats": max_cats,
					"cat_count": len(self._cat_roster),
					"narration": reason,
				}
			now = self.clock()
			existing_names = {s["profile"].name for s in self._cat_roster}
			fallback_pool = [_("麻糬"), _("布丁"), _("可可"), _("奶茶"), _("芝麻"), _("湯圓")]
			chosen = (name or "").strip()
			if not chosen:
				chosen = next((n for n in fallback_pool if n not in existing_names), _("小夥伴"))
			new_profile = draw_random_cat(chosen, rng=self.rng, adopted_timestamp=now)
			new_profile.preferences = copy.deepcopy(self.profile.preferences)
			new_personality = PersonalityEngine(
				profile=new_profile,
				state=None,
				rng=self.rng,
				clock=self.clock,
				hour_provider=self.personality.hour_provider,
				date_provider=self.personality.date_provider,
			)
			new_brain = CatBrain(rng=self.rng, clock=self.clock, profile=new_profile)
			new_life = LifeFeaturesState()
			arrival_note = new_life.new_home.start_if_new(
				tsundere=new_profile.initial_tsundere / 100.0,
				playful=new_profile.initial_playful / 100.0,
				clingy=new_profile.initial_clingy / 100.0,
			)
			# 同步更新彼此的室友貓咪名稱，讓 3D 雙聲源互動自然呼應
			for slot in self._cat_roster:
				slot["life"].second_cat.adopted = True
				slot["life"].second_cat.name = new_profile.name
			new_life.second_cat.adopted = True
			new_life.second_cat.name = self._cat_roster[0]["profile"].name

			new_slot: Dict[str, Any] = {
				"profile": new_profile,
				"personality": new_personality,
				"brain": new_brain,
				"life": new_life,
			}
			self._cat_roster.append(new_slot)
			self._active_cat_index = len(self._cat_roster) - 1
			self._bind_active_cat()
			self.personality.record_milestone("adopted")
			life_service.record_album_moment(
				self,
				f"adopted_cat_{len(self._cat_roster)}",
				_("第 {n} 隻貓入住").format(n=len(self._cat_roster)),
				"duo_meow_duet",
				arrival_note,
				spot="window_sill",
			)
			self.save_state()
			self.audio.play("meow_happy", position=(0.6, 0.7), voice_pitch=new_profile.effective_voice_pitch, urgent=True)
			msg = _("歡迎第 {idx} 隻貓咪「{name}」（{breed}、{voice}）入住！牠跟第一隻一樣能使用所有完整功能，你可以切換個別照顧，也能一鍵一起打理！{arrival}").format(
				idx=len(self._cat_roster),
				name=new_profile.name,
				breed=new_profile.breed.display_name,
				voice=new_profile.voice.display_name,
				arrival=arrival_note,
			)
			self._speak(msg, force=True)
			self._log_event(
				"INTERACT",
				"adopt_additional_cat",
				f"領養第 {len(self._cat_roster)} 隻貓咪：{new_profile.name}",
				cat=new_profile.name,
				cat_index=self._active_cat_index + 1,
				cat_count=len(self._cat_roster),
				max_cats=max_cats,
			)
			return {
				"adopted_now": True,
				"cat_index": self._active_cat_index,
				"cat_count": len(self._cat_roster),
				"max_cats": max_cats,
				"second_name": new_profile.name,
				"name": new_profile.name,
				"narration": msg,
			}

	def switch_active_cat(self, target_index: Optional[int] = None) -> Dict[str, object]:
		"""切換目前互動的貓咪，讓每一隻貓都能單獨使用全部功能。"""
		with self._lock:
			total = len(self._cat_roster)
			if total < 2:
				msg = _("目前家裡只有 {name} 一隻貓，先去商店擴增房間區域就能多領養新夥伴喔！").format(
					name=self.profile.name,
				)
				self._speak(msg, force=True)
				return {"switched": False, "cat_count": total, "narration": msg}
			shared_prefs = copy.deepcopy(self.profile.preferences)
			if target_index is None:
				next_idx = (self._active_cat_index + 1) % total
			else:
				next_idx = max(0, min(total - 1, int(target_index)))
			self._active_cat_index = next_idx
			self._bind_active_cat()
			self.profile.preferences = shared_prefs
			self.audio.play(
				"trill_greet",
				position=(self.personality.state.room_x, self.personality.state.room_y),
				voice_pitch=self.profile.effective_voice_pitch,
				urgent=True,
			)
			spot_label = self.personality.get_current_spot_label()
			msg = _("已切換成第 {idx}/{total} 隻貓：{name}（{breed}，目前在{spot}，心情 {mood}）。").format(
				idx=self._active_cat_index + 1,
				total=total,
				name=self.profile.name,
				breed=self.profile.breed.display_name,
				spot=spot_label,
				mood=self.personality.state.mood,
			)
			self._speak(msg, force=True)
			self._log_event(
				"INTERACT",
				"switch_active_cat",
				f"切換至第 {self._active_cat_index + 1}/{total} 隻貓：{self.profile.name}",
				cat=self.profile.name,
				cat_index=self._active_cat_index + 1,
				cat_count=total,
			)
			self.save_state()
			return {
				"switched": True,
				"cat_index": self._active_cat_index,
				"cat_count": total,
				"name": self.profile.name,
				"narration": msg,
			}

	def care_all_cats(self) -> Dict[str, object]:
		"""一鍵一起打理全部貓咪（餵飯、梳毛防毛球、清貓砂與毛球、安撫讓座），也保留各自外出狀態。"""
		with self._lock:
			now = self.clock()
			cared_names: List[str] = []
			away_names: List[str] = []
			for slot in self._cat_roster:
				prof = slot["profile"]
				pers = slot["personality"]
				lf = slot["life"]
				st = pers.state
				# 房間內的貓砂、腳踏墊與毛球無論貓在不在都能先清理好
				lf.litter.scoop(now)
				lf.hairball.clean()
				st.litter_cleanliness = 100
				st.litter_frac = 0.0
				if lf.is_wandering_out(now):
					away_names.append(prof.name)
					continue
				if st.satiety <= 85:
					st.satiety = 100
				st.groom_level = 100
				st.groom_frac = 0.0
				lf.hairball.brush(now)
				lf.seat_stolen = False
				st.mood = min(100, st.mood + 6)
				st.affinity = min(100, st.affinity + 2)
				st.last_interaction_ts = now
				lf.new_home.build_trust(10)
				pers.record_diary("care_count", 1)
				cared_names.append(prof.name)

			self.world.tidy_room(self.profile.name)
			self.world.on_feed_meal()
			if cared_names:
				self.audio.play("litter_scoop", position=(-0.6, 1.0), voice_pitch=self.profile.effective_voice_pitch, urgent=True)
				self.audio.play("brush_fur", position=(0.0, 0.3), voice_pitch=self.profile.effective_voice_pitch)

			parts: List[str] = []
			if cared_names:
				parts.append(_("已一次幫 {names} 餵好飯、梳毛防毛球並清乾淨貓砂與房間！").format(names="、".join(cared_names)))
			if away_names:
				parts.append(_("{names} 還在外面遊蕩，已先幫牠把飯碗與貓砂準備好了。").format(names="、".join(away_names)))
			msg = " ".join(parts) or _("所有貓咪都已經照顧得妥妥噹噹囉！")
			self._speak(msg, force=True)
			self._log_event(
				"INTERACT",
				"care_all_cats",
				msg,
				cared_count=len(cared_names),
				away_count=len(away_names),
				total_cats=len(self._cat_roster),
			)
			self.save_state()
			return {
				"outcome": "cared_all",
				"cared_names": cared_names,
				"away_names": away_names,
				"total_cats": len(self._cat_roster),
				"narration": msg,
			}

	def save_state(self, fsync: bool = False) -> bool:
		"""在鎖內快速組裝版本化狀態快照（同時保存完整多貓名冊與相容欄位），釋放鎖後再寫入硬碟。"""
		with self._lock:
			ver = max(CURRENT_SCHEMA_VERSION, self._loaded_schema_version)
			serialized_cats = [
				{
					"profile": slot["profile"].to_dict(),
					"state": slot["personality"].state.to_dict(),
					"brain": slot["brain"].to_dict(),
					"life": slot["life"].to_dict(),
				}
				for slot in self._cat_roster
			]
			payload: Dict[str, Any] = dict(self._extra_top_fields)
			payload.update({
				"version": ver,
				"schema_version": ver,
				"profile": self.profile.to_dict(),
				"state": self.personality.state.to_dict(),
				"world": self.world.state.to_dict(),
				"brain": self.brain.to_dict(),
				"economy": self.economy.state.to_dict(),
				"life": self.life.to_dict(),
				"active_cat_index": self._active_cat_index,
				"cats": serialized_cats,
			})
		return self.storage.save(payload, fsync=fsync)

	def shutdown(self) -> None:
		"""外掛結束前先記錄關機、播放門口道別並完整刷盤存檔，再安全關閉音效與專屬紀錄器。"""
		self._log_event("SYSTEM", "shutdown", f"電子貓控制器結束：{self.profile.name}")
		try:
			life_service.play_shutdown_farewell_audio(self)
		except Exception:
			pass
		self.save_state(fsync=True)
		self.audio.close()
		self.event_logger.close()
