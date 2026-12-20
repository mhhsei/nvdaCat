"""NVDA 電子貓單元測試集，驗證所有核心遊戲設計機制與 NVDA 外掛規範。"""

from __future__ import annotations

import array
import ast
import math
import os
import random
import sys
import tempfile
import types
import unittest
import wave

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN_PARENT = os.path.join(PROJECT_ROOT, "globalPlugins")
if PLUGIN_PARENT not in sys.path:
	sys.path.insert(0, PLUGIN_PARENT)

from nvdaCat.audio_engine import (
	AudioEngine,
	MAX_SAFE_PEAK,
	PASSIVE_VOCAL_CUES,
	RoomPosition,
	get_available_output_devices,
	get_recommended_wav_cues,
	mix_stereo_pcm,
)
from nvdaCat.cat_brain import CatBrain, INTENT_TO_INDEX, TinyFelinePolicyNet
from nvdaCat.cat_profile import (
	ACCESSORY_IDS,
	BREED_CATALOG,
	COMPANION_PRESET_CONFIGS,
	MILESTONE_CATALOG,
	ROOM_SPOTS,
	SLEEP_POSES,
	VOICE_CATALOG,
	draw_random_cat,
)
from nvdaCat.chaos_director import ChaosDirector
from nvdaCat.context_watcher import (
	ContextWatcher,
	EventRateBreaker,
	VK_DELETE,
	VK_RETURN,
	classify_app_category,
	get_territory_for_category,
	is_media_playing_context,
	is_meeting_or_call_context,
	is_noisy_system_notification,
)
from nvdaCat.event_logger import CatEventLogger, resolve_default_log_path
from nvdaCat.hide_seek import HideAndSeekSession
from nvdaCat.interactions import CatController
from nvdaCat.living_events import LIVING_EVENT_CATALOG, LivingEventSelector, get_living_event_count
from nvdaCat.personality_engine import PersonalityEngine
from nvdaCat.storage import CatStorage
from nvdaCat.system_sensors import SystemSensorReader
from nvdaCat.wand_game import WandGameSession
from nvdaCat.world_state import RoomWorldState, WorldEngine


class FakeClock:
	"""可手動推進時間的虛擬時鐘，方便精準測試冷卻、作息與 48 小時冷落。"""

	def __init__(self, initial: float = 1_700_000_000.0):
		self.now = initial

	def __call__(self) -> float:
		return self.now

	def advance(self, seconds: float) -> None:
		self.now += seconds


class RecordingSink:
	"""記錄背景音效輸出而不真正發出聲音的假音效裝置。"""

	def __init__(self):
		self.chunks: list[bytes] = []
		self.stopped = False
		self.closed = False

	def play(self, stereo_pcm: bytes) -> None:
		self.chunks.append(stereo_pcm)

	def stop(self) -> None:
		self.stopped = True

	def close(self) -> None:
		self.closed = True


def _compute_channel_rms(stereo_pcm: bytes) -> tuple[float, float, float]:
	"""計算立體聲 PCM 的左耳均方根音量、右耳均方根音量與最大峰值振幅。"""
	samples = array.array("h")
	samples.frombytes(stereo_pcm)
	left = [samples[i] / 32768.0 for i in range(0, len(samples), 2)]
	right = [samples[i] / 32768.0 for i in range(1, len(samples), 2)]
	left_rms = math.sqrt(sum(s * s for s in left) / max(1, len(left)))
	right_rms = math.sqrt(sum(s * s for s in right) / max(1, len(right)))
	peak = max((abs(s) for s in left + right), default=0.0)
	return left_rms, right_rms, peak


class TestNvdaCatCore(unittest.TestCase):
	"""驗證遊戲設計 20 題定案的核心邏輯與邊界保護。"""

	def test_adoption_gacha_and_serialization(self) -> None:
		rng = random.Random(42)
		cat = draw_random_cat("  麻糬  ", rng=rng, adopted_timestamp=1234.5)
		self.assertEqual(cat.name, "麻糬")
		self.assertIn(cat.breed_id, BREED_CATALOG)
		self.assertIn(cat.voice_id, VOICE_CATALOG)
		self.assertTrue(10 <= cat.initial_playful <= 95)
		restored = cat.from_dict(cat.to_dict())
		self.assertEqual(restored.name, "麻糬")
		self.assertEqual(restored.breed_id, cat.breed_id)
		self.assertEqual(restored.voice_id, cat.voice_id)

	def test_circadian_schedule_and_dynamic_pacing(self) -> None:
		cat = draw_random_cat("小花", rng=random.Random(7))
		hour_box = [7]
		engine = PersonalityEngine(cat, rng=random.Random(7), hour_provider=lambda: hour_box[0])
		self.assertEqual(engine.get_circadian_phase(), "dawn_greeting")
		hour_box[0] = 15
		self.assertEqual(engine.get_circadian_phase(), "afternoon_nap")
		nap_delay = engine.compute_next_ambient_delay_sec(user_active=True)

		hour_box[0] = 2
		self.assertEqual(engine.get_circadian_phase(), "midnight_zoomies")
		engine.state.energy = 90
		zoom_delay = engine.compute_next_ambient_delay_sec(user_active=False)
		self.assertLess(zoom_delay, nap_delay)

	def test_personality_drift_changes_archetype(self) -> None:
		cat = draw_random_cat("阿宅", rng=random.Random(3))
		engine = PersonalityEngine(cat, rng=random.Random(3))
		engine.state.playful = 50
		engine.state.clingy = 50
		engine.state.tsundere = 40
		for _ in range(18):
			engine.record_habit_activity("editor")
		self.assertGreaterEqual(engine.state.clingy, 68)
		self.assertEqual(engine.get_personality_archetype(), "黏人呼嚕怪")

	def test_random_pet_patience_and_belly_rub(self) -> None:
		cat = draw_random_cat("皮蛋", rng=random.Random(11))
		engine = PersonalityEngine(cat, rng=random.Random(11))
		# 驗證耐性會在 2 到 5 之間隨機浮動，不會每次都相同
		observed_limits = {engine.roll_pet_patience() for _ in range(25)}
		self.assertGreater(len(observed_limits), 1)
		self.assertTrue(observed_limits.issubset({2, 3, 4, 5}))

		# 親密度低時摸肚子立刻觸發兔兔踢踢
		engine.state.affinity = 30
		belly_result = engine.handle_pet(zone="belly")
		self.assertEqual(belly_result["outcome"], "belly_kick")

		# 驗證摸頭到耐性上限會警告，再多摸一下會咬人並重抽耐性
		engine.state.pet_count = 0
		engine.state.pet_patience_limit = 3
		self.assertEqual(engine.handle_pet("head")["outcome"], "purr")
		self.assertEqual(engine.handle_pet("head")["outcome"], "purr")
		self.assertEqual(engine.handle_pet("head")["outcome"], "warning")
		bite = engine.handle_pet("head")
		self.assertEqual(bite["outcome"], "bite_escape")
		self.assertEqual(engine.state.pet_count, 0)

	def test_treat_bag_refuses_when_too_full(self) -> None:
		cat = draw_random_cat("大橘", rng=random.Random(1))
		clock = FakeClock()
		engine = PersonalityEngine(cat, rng=random.Random(1), clock=clock)
		engine.state.satiety = 86
		res = engine.handle_treat_bag(clock())
		self.assertEqual(res["outcome"], "too_full")

		# 經過 3 小時自然消化後，飽足度下降就能再吃零食
		clock.advance(3 * 3600)
		res_after = engine.handle_treat_bag(clock())
		self.assertEqual(res_after["outcome"], "dash_treat")

	def test_neglect_hiding_and_personality_recovery(self) -> None:
		cat = draw_random_cat("三花", rng=random.Random(5))
		# 強制指定傲嬌三花，偏好用溫柔呼叫哄回來
		cat = cat.__class__(
			name="三花",
			breed_id="calico",
			voice_id="adult",
			quirky_habit=cat.quirky_habit,
			initial_playful=50,
			initial_clingy=40,
			initial_tsundere=75,
		)
		clock = FakeClock()
		engine = PersonalityEngine(cat, rng=random.Random(5), clock=clock)
		clock.advance(PersonalityEngine.NEGLECT_HIDE_SECONDS + 10)
		decay_result = engine.update_time_decay(clock())
		self.assertEqual(decay_result, "started_hiding")
		self.assertTrue(engine.state.hiding)

		# 三花偏好 calm_call，一次進度 +2，呼叫兩次即可成功哄出角落
		first = engine.handle_call(clock())
		self.assertEqual(first["outcome"], "still_hiding")
		second = engine.handle_call(clock())
		self.assertEqual(second["outcome"], "recovered")
		self.assertFalse(engine.state.hiding)

	def test_gift_unlocks_progress(self) -> None:
		cat = draw_random_cat("尋寶貓", rng=random.Random(9))
		engine = PersonalityEngine(cat, rng=random.Random(9))
		unlocked_1 = engine.record_gift("lost_sock")
		self.assertIn("鈴鐺羽毛逗貓棒", unlocked_1)
		self.assertIn("發動機級大呼嚕聲", unlocked_1)
		unlocked_2 = engine.record_gift("caught_bug")
		self.assertIn("深夜呼嚕小夜曲", unlocked_2)

	def test_focus_mode_tiered_exit_complaints(self) -> None:
		cat = draw_random_cat("陪讀貓", rng=random.Random(2))
		clock = FakeClock()
		engine = PersonalityEngine(cat, rng=random.Random(2), clock=clock)
		engine.enter_focus_mode(clock())
		clock.advance(4200)  # 專注 70 分鐘，解除時應該大聲抗議討抱
		exit_res = engine.exit_focus_mode(clock())
		self.assertEqual(exit_res["outcome"], "focus_off_dramatic")

	def test_context_watcher_media_quiet_and_keys(self) -> None:
		clock = FakeClock(100.0)
		watcher = ContextWatcher(clock=clock)
		self.assertEqual(classify_app_category("Code.exe", "main.py"), "editor")
		self.assertTrue(is_media_playing_context("chrome.exe", "放鬆音樂 - YouTube"))

		ev = watcher.on_foreground_change("chrome.exe", "Lo-fi Beats - YouTube")
		self.assertIsNotNone(ev)
		self.assertTrue(watcher.media_quiet)

		del_ev = watcher.on_raw_key(VK_DELETE, True)
		self.assertEqual(del_ev, {"type": "delete_key"})

		rapid_ev = None
		for _ in range(16):
			clock.advance(0.1)
			res = watcher.on_raw_key(0x41, True)
			if res is not None:
				rapid_ev = res
		self.assertEqual(rapid_ev, {"type": "rapid_typing"})

	def test_chaos_director_intervention_and_safe_keyboard_walk(self) -> None:
		clock = FakeClock(1000.0)
		director = ChaosDirector(rng=random.Random(4), clock=clock)
		telegraph = director.start_mischief("cup_push", clock())
		self.assertEqual(telegraph["outcome"], "mischief_telegraph")
		clock.advance(1.0)  # 1.5 秒內按下不行！成功阻止
		stopped = director.shout_stop("小橘", clock())
		self.assertEqual(stopped["outcome"], "stopped_mischief")

		# 測試踩鍵盤未阻止時，絕不送出真實字元
		director.start_mischief("keyboard_walk", clock())
		clock.advance(2.0)
		walked = director.poll_pending_mischief("小橘", clock())
		self.assertIsNotNone(walked)
		self.assertEqual(walked["kind"], "keyboard_walk")  # type: ignore[index]
		self.assertFalse(walked["injects_keystrokes"])  # type: ignore[index]

	def test_audio_engine_3d_pan_normalization_ducking_and_wav(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			# 寫入一個自訂的 16-bit 單聲道 WAV 驗證實體音效檔優先載入
			wav_path = os.path.join(tmpdir, "meow_happy.wav")
			with wave.open(wav_path, "wb") as wf:
				wf.setnchannels(1)
				wf.setsampwidth(2)
				wf.setframerate(22050)
				tone = array.array(
					"h",
					[int(28000 * math.sin(2 * math.pi * 500 * i / 22050)) for i in range(2205)],
				)
				wf.writeframes(tone.tobytes())

			clock = FakeClock(50.0)
			engine = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				rng=random.Random(8),
				clock=clock,
				enable_worker=False,
			)
			engine.set_volume(1.0)

			# 左前方 vs 右後方：左邊應該左聲道較大，右邊應該右聲道較大且有音量安全上限
			pcm_left = engine.render_stereo_pcm("meow_happy", RoomPosition(-2.0, 0.5), apply_jitter=False)
			l_rms, r_rms, peak = _compute_channel_rms(pcm_left)
			self.assertGreater(l_rms, r_rms * 1.4)
			self.assertLessEqual(peak, MAX_SAFE_PEAK + 0.02)

			pcm_right = engine.render_stereo_pcm("meow_happy", RoomPosition(2.0, -1.5), apply_jitter=False)
			l2_rms, r2_rms, _ = _compute_channel_rms(pcm_right)
			self.assertGreater(r2_rms, l2_rms * 1.4)

			# 測試語音避讓：NVDA 說話期間音量明顯壓低
			engine.notify_speech_active(hold_seconds=2.0)
			pcm_ducked = engine.render_stereo_pcm("meow_happy", RoomPosition(-2.0, 0.5), apply_jitter=False)
			l_ducked, _, _ = _compute_channel_rms(pcm_ducked)
			self.assertLess(l_ducked, l_rms * 0.4)
			engine.close()

	def test_storage_atomic_save_load_and_corrupt_recovery(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			save_file = os.path.join(tmpdir, "cat.json")
			storage = CatStorage(save_file)
			self.assertIsNone(storage.load())
			self.assertTrue(storage.save({"hello": "cat"}))
			self.assertEqual(storage.load(), {"hello": "cat"})

			with open(save_file, "w", encoding="utf-8") as bad:
				bad.write("{broken json")
			self.assertIsNone(storage.load())

	def test_controller_media_quiet_and_narration_toggle(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(500.0)
			storage = CatStorage(os.path.join(tmpdir, "save.json"))
			sink = RecordingSink()
			audio = AudioEngine(sounds_dir=tmpdir, playback_sink=sink, clock=clock, enable_worker=False)
			ctrl = CatController(
				storage=storage,
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(10),
				clock=clock,
			)
			ctrl.adopt_cat("小白")
			spoken.clear()

			# 切換到 YouTube 影音時，一般按鍵不吵，但重大事件「送禮物」依然要提醒
			ctrl.handle_foreground_change("chrome.exe", "Music - YouTube")
			self.assertIsNone(ctrl.handle_raw_key(VK_DELETE, True))
			gift_res = ctrl.trigger_gift_event()
			self.assertEqual(gift_res["event"], "gift_drop")
			self.assertEqual(len(spoken), 1)

			# 切為純真實音效模式後，一般摸頭不再念旁白，但查詢狀態仍會說話
			spoken.clear()
			self.assertFalse(ctrl.toggle_narration())
			spoken.clear()
			ctrl.pet_cat()
			self.assertEqual(spoken, [])
			status = ctrl.query_status()
			self.assertIn("小白", status)
			self.assertEqual(len(spoken), 1)
			ctrl.shutdown()

	def test_global_plugin_static_compliance(self) -> None:
		plugin_path = os.path.join(PLUGIN_PARENT, "nvdaCat", "__init__.py")
		with open(plugin_path, "r", encoding="utf-8") as f:
			source = f.read()
		tree = ast.parse(source)
		self.assertNotIn("__gestures", source)
		self.assertNotIn("typing_extensions", source)

		# 模擬 NVDA 核心模組實際載入並執行 GlobalPlugin，驗證初始化、掛鉤與結束清理
		class DummyGlobalPlugin:
			def __init__(self):
				pass

			def terminate(self):
				pass

		class DummyAction:
			def __init__(self):
				self.handlers = []

			def register(self, fn):
				self.handlers.append(fn)

			def unregister(self, fn):
				if fn in self.handlers:
					self.handlers.remove(fn)

		pre_speech_hook = DummyAction()
		raw_key_hook = DummyAction()
		tools_items = []
		removed_items = []

		class DummyToolsMenu:
			def Append(self, item_id, label):
				item = (item_id, label)
				tools_items.append(item)
				return item

			def Remove(self, item):
				removed_items.append(item)

		class DummySysTray:
			def __init__(self):
				self.toolsMenu = DummyToolsMenu()
				self.bound = []

			def Bind(self, evt, handler, item):
				self.bound.append((evt, handler, item))

		dummy_tray = DummySysTray()
		with tempfile.TemporaryDirectory() as tmpdir:
			fake_modules = {
				"NVDAState": types.SimpleNamespace(WritePaths=types.SimpleNamespace(configDir=tmpdir)),
				"addonHandler": types.SimpleNamespace(initTranslation=lambda: None),
				"controlTypes": types.SimpleNamespace(State=types.SimpleNamespace(PROTECTED="PROTECTED")),
				"globalPluginHandler": types.SimpleNamespace(GlobalPlugin=DummyGlobalPlugin),
				"gui": types.SimpleNamespace(mainFrame=types.SimpleNamespace(sysTrayIcon=dummy_tray)),
				"inputCore": types.SimpleNamespace(decide_handleRawKey=raw_key_hook),
				"logHandler": types.SimpleNamespace(log=types.SimpleNamespace(debugWarning=lambda m: None)),
				"scriptHandler": types.SimpleNamespace(script=lambda **kw: (lambda fn: fn)),
				"speech": types.SimpleNamespace(),
				"speech.extensions": types.SimpleNamespace(pre_speech=pre_speech_hook),
				"speech.priorities": types.SimpleNamespace(SpeechPriority=types.SimpleNamespace(NOW=2, NORMAL=0)),
				"ui": types.SimpleNamespace(message=lambda *a, **kw: None),
				"wx": types.SimpleNamespace(
					CallAfter=lambda *a, **kw: None,
					ID_ANY=-1,
					EVT_MENU="EVT_MENU",
					Dialog=object,
				),
			}
			import importlib
			import nvdaCat
			import nvdaCat.ui_panel as ui_panel
			saved = {k: sys.modules.get(k) for k in fake_modules}
			try:
				sys.modules.update(fake_modules)
				importlib.reload(ui_panel)
				reloaded = importlib.reload(nvdaCat)
				self.assertTrue(hasattr(reloaded, "GlobalPlugin"))
				plugin = reloaded.GlobalPlugin()
				self.assertEqual(len(tools_items), 1)
				next_called = []
				fake_obj = types.SimpleNamespace(appModule=types.SimpleNamespace(appName="code"), name="main.py")
				plugin.event_foreground(fake_obj, lambda: next_called.append(True))
				self.assertEqual(next_called, [True])
				focus_called = []
				fake_pw = types.SimpleNamespace(states={"PROTECTED"})
				plugin.event_gainFocus(fake_pw, lambda: focus_called.append(True))
				self.assertEqual(focus_called, [True])
				alert_called = []
				plugin.event_alert(fake_obj, lambda: alert_called.append(True))
				self.assertEqual(alert_called, [True])
				uia_called = []
				plugin.event_UIA_notification(fake_obj, lambda: uia_called.append(True), displayString="完成")
				self.assertEqual(uia_called, [True])
				self.assertTrue(plugin._on_raw_key(vkCode=0x41, pressed=True))
				self.assertEqual(len(pre_speech_hook.handlers), 1)
				self.assertEqual(len(raw_key_hook.handlers), 1)
				plugin.terminate()
				self.assertEqual(len(removed_items), 1)
				self.assertEqual(pre_speech_hook.handlers, [])
				self.assertEqual(raw_key_hook.handlers, [])
			finally:
				for key, old_val in saved.items():
					if old_val is None:
						sys.modules.pop(key, None)
					else:
						sys.modules[key] = old_val
				importlib.reload(nvdaCat)

		# 確認預設全域快捷鍵精簡到只有 2 個（開啟面板與喊不行）
		self.assertEqual(source.count('gesture="kb:'), 2)
		self.assertIn('gesture="kb:NVDA+alt+c"', source)
		self.assertIn('gesture="kb:NVDA+alt+x"', source)

		# 確認 AST 中確實包含 GlobalPlugin 類別定義
		if_nodes = [node for node in tree.body if isinstance(node, ast.If)]
		self.assertTrue(if_nodes)

	def test_moving_3d_stereo_trajectory_and_living_cues(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			engine = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				rng=random.Random(12),
				enable_worker=False,
			)
			engine.set_volume(1.0)
			# 確認音效從房間最左 (-2.5) 移動到最右 (+2.5) 時，前半段左耳大、後半段右耳大
			pcm = engine.render_moving_stereo_pcm(
				"zoomies_run",
				RoomPosition(-2.5, 0.2),
				RoomPosition(2.5, 0.2),
				apply_jitter=False,
			)
			half = (len(pcm) // 4) * 2
			l1, r1, peak1 = _compute_channel_rms(pcm[:half])
			l2, r2, peak2 = _compute_channel_rms(pcm[half:])
			self.assertGreater(l1, r1 * 1.3)
			self.assertGreater(r2, l2 * 1.3)
			self.assertLessEqual(max(peak1, peak2), MAX_SAFE_PEAK + 0.02)

			# 確認所有新增的居家生活擬音都能安全合成與播放且不超標
			for cue in (
				"eat_crunch",
				"drink_lap",
				"litter_dig",
				"litter_scoop",
				"brush_fur",
				"scratch_post",
				"jump_desk",
				"cardboard_rustle",
				"collar_bell",
				"stretch_yawn",
				"nuzzle_purr",
				"bowl_clink",
				"welcome_home",
			):
				c_pcm = engine.render_stereo_pcm(cue, RoomPosition(0.0, 0.5), apply_jitter=False)
				_, _, peak = _compute_channel_rms(c_pcm)
				self.assertGreater(len(c_pcm), 100)
				self.assertLessEqual(peak, MAX_SAFE_PEAK + 0.02)
			engine.close()

	def test_care_routine_feeding_and_proactive_reminders(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(2000.0)
			storage = CatStorage(os.path.join(tmpdir, "save.json"))
			audio = AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False)
			ctrl = CatController(
				storage=storage,
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(14),
				clock=clock,
			)
			ctrl.adopt_cat("阿福")
			spoken.clear()

			# 貓砂髒了先清貓砂，乾淨時則幫牠梳毛
			ctrl.personality.state.litter_cleanliness = 25
			care_msg = ctrl.personality.check_care_reminder()
			# 先將飽足拉高以測試貓砂提醒
			ctrl.personality.state.satiety = 60
			care_msg = ctrl.personality.check_care_reminder()
			self.assertIsNotNone(care_msg)
			self.assertEqual(care_msg["outcome"], "litter_reminder")  # type: ignore[index]

			cleaned = ctrl.care_routine()
			self.assertEqual(cleaned["outcome"], "cleaned_litter")
			self.assertEqual(ctrl.personality.state.litter_cleanliness, 100)

			brushed = ctrl.care_routine()
			self.assertEqual(brushed["outcome"], "brushed_fur")
			self.assertEqual(ctrl.personality.state.groom_level, 100)

			# 餵正餐會跑去飯碗大口吃飽
			ctrl.personality.state.satiety = 20
			fed = ctrl.feed_meal()
			self.assertEqual(fed["outcome"], "ate_meal")
			self.assertEqual(ctrl.personality.state.satiety, 65)
			ctrl.shutdown()

	def test_four_pet_zones_and_presence_tiers(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(3000.0)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(15),
				clock=clock,
			)
			ctrl.adopt_cat("花花")
			ctrl.personality.state.pet_patience_limit = 5

			# 依序切換四個摸貓部位：頭頂 -> 下巴 -> 背上 -> 肚子
			self.assertEqual(ctrl.cycle_pet_zone(), "chin")
			chin_res = ctrl.pet_cat()
			self.assertEqual(chin_res["cue"], "purr_loud")

			self.assertEqual(ctrl.cycle_pet_zone(), "back")
			back_res = ctrl.pet_cat()
			self.assertEqual(back_res["cue"], "stretch_yawn")

			self.assertEqual(ctrl.cycle_pet_zone(), "belly")
			self.assertEqual(ctrl.cycle_pet_zone(), "head")

			# 存在感三檔（黏人 < 自然 < 低調）的間隔應明顯遞增
			high_delay = ctrl.personality.compute_next_ambient_delay_sec(False, "high")
			normal_delay = ctrl.personality.compute_next_ambient_delay_sec(False, "normal")
			low_delay = ctrl.personality.compute_next_ambient_delay_sec(False, "low")
			self.assertLess(high_delay, normal_delay)
			self.assertLess(normal_delay, low_delay)
			self.assertEqual(ctrl.cycle_presence_level(), "low")
			self.assertEqual(ctrl.cycle_presence_level(), "high")
			ctrl.shutdown()

	def test_coworking_typing_pause_late_night_and_welcome_home(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(4000.0)
			date_box = ["2026-12-17"]
			hour_box = [14]
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(16),
				clock=clock,
				hour_provider=lambda: hour_box[0],
				date_provider=lambda: date_box[0],
			)
			ctrl.adopt_cat("年糕")
			spoken.clear()

			# 連續打字 10 下後停下來 4 秒，觸發陪工呼嚕蹭蹭
			for _ in range(10):
				clock.advance(0.15)
				ctrl.handle_raw_key(0x41, True)
			clock.advance(4.2)
			pause_ev = ctrl.tick_background(clock())
			self.assertIsNotNone(pause_ev)
			self.assertEqual(pause_ev["event"], "typing_pause")  # type: ignore[index]

			# 離座 30 分鐘後回到電腦前敲鍵盤，觸發回家迎接與隔天陪伴天數 +1
			date_box[0] = "2026-12-18"
			clock.advance(1800.0)
			ret_ev = ctrl.handle_raw_key(0x42, True)
			self.assertIsNotNone(ret_ev)
			self.assertEqual(ret_ev["event"], "idle_return")  # type: ignore[index]
			self.assertEqual(ctrl.personality.state.companionship_days, 2)

			# 切換到凌晨 2 點打字，會輕聲催主人去睡覺
			hour_box[0] = 2
			clock.advance(5.0)
			night_ev = ctrl.handle_raw_key(0x43, True)
			self.assertIsNotNone(night_ev)
			self.assertEqual(night_ev["event"], "late_night_nudge")  # type: ignore[index]
			ctrl.shutdown()

	def test_backward_compatible_v01_save_loading(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			save_path = os.path.join(tmpdir, "v01_save.json")
			storage = CatStorage(save_path)
			# 模擬舊版 v0.1.0 不含 v0.2.0 新欄位的存檔
			storage.save({
				"version": 1,
				"profile": {
					"name": "舊版咪咪",
					"breed_id": "calico",
					"voice_id": "kitten",
					"quirky_habit": "愛偷聽你快速打字",
					"initial_playful": 55,
					"initial_clingy": 42,
					"initial_tsundere": 72,
					"adopted_timestamp": 100.0,
					"preferences": {"narration_enabled": True, "master_volume": 0.8},
				},
				"state": {
					"mood": 70,
					"energy": 60,
					"satiety": 50,
					"affinity": 40,
					"last_interaction_ts": 100.0,
				},
			})
			clock = FakeClock(5000.0)
			ctrl = CatController(
				storage=storage,
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				clock=clock,
			)
			self.assertFalse(ctrl.needs_adoption)
			self.assertEqual(ctrl.profile.name, "舊版咪咪")
			self.assertEqual(ctrl.profile.preferences.presence_level, "normal")
			self.assertEqual(ctrl.personality.state.litter_cleanliness, 90)
			welcome = ctrl.check_welcome_home()
			self.assertIsNotNone(welcome)
			self.assertEqual(welcome["outcome"], "welcome_home")  # type: ignore[index]
			ctrl.shutdown()

	def test_menu_actions_dynamic_labels_and_execution(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(6000.0)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(20),
				clock=clock,
			)
			ctrl.adopt_cat("豆花")

			# 模擬肚子餓且貓砂髒了，檢查單一清單標籤有沒有動態出現貼心提醒
			ctrl.personality.state.satiety = 20
			ctrl.personality.state.litter_cleanliness = 40
			actions = dict(ctrl.get_menu_actions())
			self.assertIn("肚子餓了", actions["feed_meal"])
			self.assertIn("清貓砂", actions["tidy_room"])
			self.assertIn("豆花", ctrl.get_panel_summary())

			# 透過清單動作執行抓下巴、改名字與開啟專注模式
			chin = ctrl.execute_menu_action("pet_chin")
			self.assertFalse(chin["should_close"])
			self.assertEqual(ctrl.rename_cat("黑糖"), "黑糖")
			rename_prompt = ctrl.execute_menu_action("rename_cat")
			self.assertTrue(rename_prompt["needs_rename_prompt"])

			focus_on = ctrl.execute_menu_action("toggle_focus")
			self.assertTrue(focus_on["should_close"])
			ctrl.shutdown()

	def test_new_cues_cache_and_custom_wav_pack(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			custom_dir = os.path.join(tmpdir, "real_pack")
			os.makedirs(custom_dir, exist_ok=True)
			engine = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				rng=random.Random(30),
				enable_worker=False,
			)
			new_cues = (
				"chirp_ekekek",
				"knead_blanket",
				"cat_sneeze",
				"cat_hiccup",
				"head_shake",
				"paw_lick",
				"ball_roll",
				"bag_roll",
				"door_scratch",
				"high_jump_down",
				"soft_rain",
				"fountain_water",
				"wand_swish",
				"tug_growl",
				"pomodoro_chime",
			)
			for cue in new_cues:
				pcm = engine.render_stereo_pcm(cue, RoomPosition(-0.4, 0.7), apply_jitter=False)
				_, _, peak = _compute_channel_rms(pcm)
				self.assertGreater(len(pcm), 100)
				self.assertLessEqual(peak, MAX_SAFE_PEAK + 0.02)
				self.assertIn(cue, engine._synth_cache)

			# 測試即時切換真實 .wav 音效包資料夾
			wav_path = os.path.join(custom_dir, "cat_sneeze.wav")
			with wave.open(wav_path, "wb") as wf:
				wf.setnchannels(1)
				wf.setsampwidth(2)
				wf.setframerate(22050)
				wf.writeframes(array.array("h", [12000] * 1100).tobytes())
			engine.set_custom_sounds_dir(custom_dir)
			loaded_pcm = engine.render_stereo_pcm("cat_sneeze", RoomPosition(0.0, 0.5), apply_jitter=False)
			self.assertGreater(len(loaded_pcm), 500)
			self.assertIn("cat_sneeze", engine._wav_cache)
			engine.close()

	def test_wand_game_dual_modes_and_scoring(self) -> None:
		clock = FakeClock(7000.0)
		session = WandGameSession("雪球", mode="challenge", rng=random.Random(31), clock=clock)
		stalk = session.swish("left", clock())
		self.assertEqual(stalk["event"], "wand_stalk")
		clock.advance(0.6)  # 在 1.4 秒內拉開成功
		dodged = session.pull_away(clock())
		self.assertEqual(dodged["event"], "wand_dodged")
		self.assertEqual(session.score, 10)

		# 故意不拉開讓牠咬住
		session.swish("right", clock())
		clock.advance(2.0)
		caught = session.poll_timeout(clock())
		self.assertIsNotNone(caught)
		self.assertEqual(caught["event"], "wand_caught")  # type: ignore[index]

		# 切換到自由舒壓模式與拔河
		self.assertEqual(session.toggle_mode(), "chill")
		chill_res = session.swish("center", clock())
		self.assertEqual(chill_res["event"], "wand_chill")
		tug = session.let_catch(clock())
		self.assertEqual(tug["event"], "wand_tug")
		self.assertEqual(session.score, 15)
		self.assertIn("15分", session.get_summary())

	def test_pomodoro_diary_furniture_weather_occasions_and_settings(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(8000.0)
			date_box = ["2026-12-25"]
			hour_box = [20]
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(32),
				clock=clock,
				hour_provider=lambda: hour_box[0],
				date_provider=lambda: date_box[0],
			)
			ctrl.adopt_cat("奶酪")
			spoken.clear()

			# 測試無鎖事件佇列 (微秒級入列 + 背景批次消化)
			ctrl.enqueue_foreground_change("code.exe", "main.py")
			for _ in range(5):
				ctrl.enqueue_raw_key(0x41, True)
			ctrl.enqueue_raw_key(VK_DELETE, True)
			self.assertEqual(ctrl.drain_pending_events(), 7)
			self.assertEqual(ctrl.personality.state.diary.keystrokes, 6)

			# 測試 25 分鐘陪工番茄鐘啟動與時間到提醒
			pomo = ctrl.toggle_pomodoro(25)
			self.assertTrue(pomo["active"])
			clock.advance(25 * 60 + 2)
			done_ev = ctrl.tick_background(clock())
			self.assertIsNotNone(done_ev)
			self.assertEqual(done_ev["event"], "pomodoro_done")  # type: ignore[index]
			self.assertEqual(ctrl.personality.state.diary.pomodoros_done, 1)

			# 測試統一商店購買家具裝飾與主房間格位擺設／撤下
			ctrl.economy.state.coins = 1000
			buy_decor_res = ctrl.execute_shop_action("buy_decor:cardboard_castle")
			self.assertTrue(buy_decor_res["ok"])
			self.assertEqual(ctrl.world.state.placed_decor.get("desk_side"), "cardboard_castle")
			cleared = ctrl.place_room_decor("desk_side", "")
			self.assertTrue(cleared["ok"])
			self.assertNotIn("desk_side", ctrl.world.state.placed_decor)

			# 測試節日彩蛋（聖誕節每天只觸發一次）與每日小日記
			occasion = ctrl.check_special_occasion()
			self.assertIsNotNone(occasion)
			self.assertIn("聖誕快樂", str(occasion["narration"]))  # type: ignore[index]
			self.assertIsNone(ctrl.check_special_occasion())

			diary_text = ctrl.read_daily_diary()
			self.assertIn("敲了6下鍵盤", diary_text)
			self.assertIn("1次專心番茄鐘", diary_text)

			# 測試天氣氛圍與 NVDA 設定即時套用
			self.assertEqual(ctrl.cycle_weather_mode(), "rainy")
			ctrl.apply_settings(
				master_volume=0.6,
				ducking_ratio=0.3,
				presence_level="high",
				weather_mode="cozy_winter",
				narration_enabled=False,
				keyboard_mischief_enabled=False,
				midnight_zoomies_enabled=False,
				owner_birthday="12/25",
				custom_sounds_dir="",
			)
			self.assertEqual(ctrl.profile.preferences.owner_birthday, "12-25")
			self.assertFalse(ctrl.profile.preferences.midnight_zoomies_enabled)
			self.assertEqual(ctrl.personality.get_effective_weather("auto_season", month=1), "cozy_winter")
			ctrl.shutdown()

	def test_v05_acoustics_tricks_hide_seek_lingering_mood_and_smart_tabs(self) -> None:
		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(9000.0)
			audio = AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), rng=random.Random(50), clock=clock, enable_worker=False)

			# 1. 驗證紙箱悶音(enclosed)、房間殘響(room_reverb)與聲道共鳴貓聲都不超標
			for env in ("intimate", "enclosed", "room_reverb"):
				pcm_meow = audio.render_stereo_pcm("meow_happy", RoomPosition(0.5, 0.7), apply_jitter=False, acoustic_env=env)
				pcm_purr = audio.render_stereo_pcm("purr_loud", RoomPosition(0.0, 0.4), apply_jitter=False, acoustic_env=env)
				_, _, peak_m = _compute_channel_rms(pcm_meow)
				_, _, peak_p = _compute_channel_rms(pcm_purr)
				self.assertGreater(len(pcm_meow), 500)
				self.assertLessEqual(max(peak_m, peak_p), MAX_SAFE_PEAK + 0.02)
			self.assertIn("meow_happy", get_recommended_wav_cues())

			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(50),
				clock=clock,
			)
			ctrl.adopt_cat("糰子")
			spoken.clear()

			# 2. 驗證才藝訓練從 0 -> 35 -> 70 -> 100 學會後表演
			ctrl.personality.state.mood = 80
			p1 = ctrl.train_or_perform_trick("shake_paw")
			self.assertEqual(p1["outcome"], "practiced_trick")
			p2 = ctrl.train_or_perform_trick("shake_paw")
			self.assertEqual(p2["outcome"], "practiced_trick")
			p3 = ctrl.train_or_perform_trick("shake_paw")
			self.assertEqual(p3["outcome"], "mastered_trick")
			self.assertIn("shake_paw", ctrl.personality.get_mastered_tricks())
			perf = ctrl.train_or_perform_trick("shake_paw")
			self.assertEqual(perf["outcome"], "performed_trick")

			# 3. 驗證 3D 聽音躲貓貓遊戲流程與主動邀請置頂
			invite = ctrl.trigger_spontaneous_hide_seek()
			target_spot = str(invite["spot"])
			daily_actions = ctrl.get_menu_actions(tab="daily")
			self.assertEqual(daily_actions[0][0], "open_hide_seek")  # 躲起來邀請自動置頂第一項

			hs = ctrl.create_hide_seek_session()
			wrong_spot = "window_sill" if target_spot != "window_sill" else "cardboard_box"
			wrong_res = hs.guess_spot(wrong_spot)
			self.assertEqual(wrong_res["outcome"], "wrong_guess")
			win_res = hs.guess_spot(target_spot)
			self.assertEqual(win_res["outcome"], "found_cat")
			ctrl.finish_hide_seek_session(hs)
			self.assertEqual(ctrl.personality.state.diary.hide_seek_wins, 1)
			self.assertEqual(ctrl.personality.get_emotional_state(clock()), "excited")

			# 4. 驗證 5 分鐘延續性情緒（吃飽懶洋洋、賭氣、時間到回歸平靜）
			ctrl.personality.state.satiety = 20
			ctrl.feed_meal()
			self.assertEqual(ctrl.personality.get_emotional_state(clock()), "food_coma")
			# 精力已滿時吃飽犯睏不可在「入睡／睡醒」間無限循環
			ctrl.personality.state.energy = 100
			ctrl.personality.state.activity_mode = "awake"
			ctrl.personality.state.mode_until_ts = clock() + 600.0
			for _ in range(5):
				self.assertIsNone(ctrl.personality.evaluate_rest_cycle(clock()))
				clock.advance(1.0)
			# 若已睡著且剛因精力滿醒來，也不會立刻再被 food_coma 塞回熟睡
			ctrl.personality.enter_rest_mode("sleeping", 600.0, clock())
			ctrl.personality.state.energy = 90
			first_wake = ctrl.personality.evaluate_rest_cycle(clock())
			self.assertIsNotNone(first_wake)
			self.assertEqual(first_wake["event"], "woke_up")  # type: ignore[index]
			clock.advance(1.0)
			self.assertIsNone(ctrl.personality.evaluate_rest_cycle(clock()))
			clock.advance(310.0)
			self.assertEqual(ctrl.personality.get_emotional_state(clock()), "normal")

			# 5. 驗證防迷路雙分頁與飢餓急事置頂
			ctrl.personality.state.satiety = 15
			daily_hungry = ctrl.get_menu_actions(tab="daily")
			life_tab = ctrl.get_menu_actions(tab="life")
			self.assertEqual(daily_hungry[0][0], "feed_meal")
			self.assertTrue(any(aid == "toggle_focus" for aid, _ in life_tab))
			self.assertTrue(any(aid == "open_tricks" for aid, _ in life_tab))
			ctrl.shutdown()

	def test_bundled_real_sound_pack_integrity(self) -> None:
		sounds_dir = os.path.join(PLUGIN_PARENT, "nvdaCat", "sounds")
		wav_files = sorted(fn for fn in os.listdir(sounds_dir) if fn.endswith(".wav"))
		self.assertGreaterEqual(len(wav_files), 30)
		engine = AudioEngine(
			sounds_dir=sounds_dir,
			playback_sink=RecordingSink(),
			rng=random.Random(60),
			enable_worker=False,
		)
		for fn in wav_files:
			cue = fn[:-4]
			pcm = engine.render_stereo_pcm(cue, RoomPosition(0.3, 0.6), apply_jitter=False)
			l_rms, r_rms, peak = _compute_channel_rms(pcm)
			self.assertGreater(max(l_rms, r_rms), 0.001, f"{fn} unexpectedly silent")
			self.assertLessEqual(peak, MAX_SAFE_PEAK + 0.02, f"{fn} exceeded safe peak")
			self.assertIn(cue, engine._wav_cache)
		engine.close()

	def test_v070_lively_companion_and_milestones(self) -> None:
		"""完整驗證 v0.7.0 的 12 項活體互動、情感連結與回憶里程碑機制。"""
		with tempfile.TemporaryDirectory() as tmpdir:
			clock = FakeClock()
			spoken: list[str] = []
			audio = AudioEngine(
				playback_sink=RecordingSink(),
				rng=random.Random(70),
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "save.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(70),
				clock=clock,
			)
			ctrl.adopt_cat("奶蓋")
			ctrl.personality.hour_provider = lambda: 11
			ctrl.profile.preferences.weather_mode = "sunny"
			self.assertIn("adopted", {m.get("id") for m in ctrl.personality.state.memories})

			# #17 晴天日光浴 + #7 話癆聊天（晴天懶洋洋 / 高心情甜膩 / 高傲嬌頂嘴）
			self.assertTrue(ctrl.personality.is_sunbathing("sunny"))
			ctrl.personality.state.tsundere = 20
			sun_chat = ctrl.chat_with_cat()
			self.assertEqual(sun_chat["outcome"], "chat_sun")

			ctrl.personality.state.tsundere = 80
			ctrl.chat_with_cat()
			sassy_chat = ctrl.chat_with_cat()
			self.assertEqual(sassy_chat["outcome"], "chat_sassy")

			# #13 輕拍貓屁股（喜歡 vs 會抗議兩派體質）
			ctrl.profile.loves_butt_pats = True
			self.assertEqual(ctrl.pat_cat_butt()["outcome"], "butt_pat_happy")
			ctrl.profile.loves_butt_pats = False
			ctrl.personality.state.butt_pat_count = 0
			self.assertEqual(ctrl.pat_cat_butt()["outcome"], "butt_pat_shy")
			self.assertEqual(ctrl.pat_cat_butt()["outcome"], "butt_pat_shy")
			self.assertEqual(ctrl.pat_cat_butt()["outcome"], "butt_pat_protest")

			# #10 每天一次撒貓薄荷，期間無限嚕肚子不翻臉、同日第二次進入冷卻
			catnip_res = ctrl.give_catnip()
			self.assertEqual(catnip_res["outcome"], "catnip_high")
			self.assertIn("first_catnip", {m.get("id") for m in ctrl.personality.state.memories})
			for _i in range(6):
				belly_res = ctrl.personality.handle_pet("belly", clock.now)
				self.assertEqual(belly_res["outcome"], "catnip_belly")
			self.assertEqual(ctrl.give_catnip()["outcome"], "catnip_cooldown")
			clock.advance(70.0)
			self.assertFalse(ctrl.personality.is_catnip_active(clock.now))

			# #4 空氣獵人抓飛蛾 與 #14 窗台對罵情敵劇場
			hunter_res = ctrl.trigger_air_hunter()
			self.assertEqual(hunter_res["event"], "air_hunter")
			self.assertEqual(ctrl.personality.state.current_spot, "desk_left")

			rival_res = ctrl.trigger_window_rival()
			self.assertEqual(rival_res["event"], "window_rival_drama")
			self.assertEqual(ctrl.personality.state.current_spot, "window_sill")

			# #15 可愛睡姿輪換與夢話劇場
			pose = ctrl.personality.rotate_sleep_pose()
			self.assertIn(pose, SLEEP_POSES)
			dream_ev = ctrl.chaos.create_dream_talk_event(
				ctrl.profile.name,
				ctrl.personality.state.current_spot,
			)
			self.assertIn(dream_ev["cue"], ("purr_soft", "meow_lazy"))
			self.assertTrue(str(dream_ev["narration"]))

			# #12 Enter 鍵寫完這段小拉拉隊 與 #5 忙太久吃醋爭寵置頂安撫
			watcher = ContextWatcher(clock=clock)
			watcher.on_foreground_change("code", "editor.py", clock.now)
			for _i in range(22):
				clock.advance(0.4)
				watcher.on_raw_key(65, True, clock.now)
			cheer_ev = watcher.on_raw_key(VK_RETURN, True, clock.now)
			self.assertEqual(cheer_ev, {"type": "paragraph_done"})

			for _i in range(20):
				clock.advance(0.4)
				watcher.on_raw_key(66, True, clock.now)
			last_interact = ctrl.personality.state.last_interaction_ts
			clock.advance(650.0)
			jealous_ev = watcher.check_jealousy_trigger(last_interact, clock.now)
			self.assertEqual(jealous_ev, {"type": "jealous_trigger"})
			ctrl.personality.trigger_jealousy()
			self.assertTrue(ctrl.personality.state.jealous_active)
			self.assertEqual(ctrl.get_menu_actions(tab="daily")[0][0], "chat_cat")
			soothed = ctrl.chat_with_cat()
			self.assertEqual(soothed["outcome"], "chat_soothed_jealousy")
			self.assertFalse(ctrl.personality.state.jealous_active)

			# #8 15 分鐘枕邊呼嚕助眠模式開啟、跳動與時間到自動靜音關閉
			purr_on = ctrl.toggle_sleep_purr(minutes=1)
			self.assertTrue(purr_on["active"])
			self.assertIsNotNone(ctrl._sleep_purr_end_ts)
			clock.advance(65.0)
			ctrl.tick_background()
			self.assertIsNone(ctrl._sleep_purr_end_ts)

			# #16 抱進懷裡跟呼吸節奏哄睡 + #18 成長回憶錄里程碑
			menu_res = ctrl.execute_menu_action("open_cuddle")
			self.assertTrue(menu_res.get("needs_cuddle_dialog"))
			cuddle = ctrl.create_cuddle_session()
			for _step in range(cuddle.TARGET_SYNCS):
				cuddle.next_pulse(clock.now)
				clock.advance(0.5)
				stroke_res = cuddle.stroke(clock.now)
				clock.advance(1.5)
			self.assertTrue(cuddle.asleep)
			self.assertEqual(stroke_res["outcome"], "lullaby_asleep")
			ctrl.finish_cuddle_session(cuddle)
			self.assertIn("first_cuddle_sleep", {m.get("id") for m in ctrl.personality.state.memories})
			self.assertEqual(ctrl.personality.get_emotional_state(clock.now), "cozy")

			memoir_text = ctrl.read_memories()
			self.assertIn(MILESTONE_CATALOG["adopted"], memoir_text)
			self.assertIn(MILESTONE_CATALOG["first_cuddle_sleep"], memoir_text)
			ctrl.shutdown()

	def test_v080_living_world_engine_and_causality(self) -> None:
		"""驗證 v0.8.0 完整世界引擎：物理物件因果、碗量消長、球位、杯子、日照毛溫與存檔相容。"""
		with tempfile.TemporaryDirectory() as tmpdir:
			clock = FakeClock()
			spoken: list[str] = []
			save_path = os.path.join(tmpdir, "world_save.json")
			audio = AudioEngine(
				playback_sink=RecordingSink(),
				rng=random.Random(80),
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(save_path),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(80),
				clock=clock,
				hour_provider=lambda: 12,
			)
			ctrl.adopt_cat("麻糬")
			ctrl.profile.preferences.weather_mode = "sunny"

			# 1. 飯碗乾乾會隨自主進食變少，碗空了會敲碗提醒，餵正餐會補滿兩碗
			ctrl.personality.state.satiety = 45
			ctrl.world.state.food_bowl_level = 60
			eat_step = ctrl.run_world_step(clock.now)
			self.assertEqual(eat_step["action"], "autonomous_eat")
			self.assertEqual(ctrl.world.state.food_bowl_level, 35)
			self.assertEqual(ctrl.personality.state.satiety, 67)

			ctrl.personality.state.satiety = 30
			ctrl.world.state.food_bowl_level = 5
			empty_step = ctrl.run_world_step(clock.now)
			self.assertEqual(empty_step["action"], "empty_food_bowl")
			self.assertEqual(empty_step["cue"], "bowl_clink")

			ctrl.feed_meal()
			self.assertEqual(ctrl.world.state.food_bowl_level, 100)
			self.assertEqual(ctrl.world.state.water_bowl_level, 100)

			# 2. 推倒杯子未整理前會持續保留在地板上並置頂「整理房間」，整理後恢復
			ctrl.trigger_mischief_event("cup_push")
			clock.advance(2.0)
			ctrl.tick_background(clock.now)
			self.assertTrue(ctrl.world.state.desk_cup_knocked)
			self.assertTrue(ctrl.world.needs_room_tidy())
			self.assertIn("桌邊杯子倒了", ctrl.get_panel_summary())
			self.assertEqual(ctrl.get_menu_actions(tab="daily")[0][0], "tidy_room")

			tidy_res = ctrl.execute_menu_action("tidy_room")
			self.assertFalse(ctrl.world.state.desk_cup_knocked)
			self.assertFalse(ctrl.world.needs_room_tidy())
			self.assertTrue(str(tidy_res.get("narration") or ""))

			# 3. 鈴鐺球位置會真實變動並隨存檔持久化，水碗隨時間自然蒸發
			engine_probe = WorldEngine(
				state=RoomWorldState(
					food_bowl_level=100,
					water_bowl_level=100,
					bell_ball_spot="desk_left",
				),
				rng=random.Random(3),
				clock=clock,
			)
			moved_ball = False
			for _attempt in range(30):
				step = engine_probe.decide_autonomous_step(
					cat_name="麻糬",
					current_spot="desk_right",
					satiety=95,
					energy=80,
					mood=80,
					weather="sunny",
					hour=12,
					now_ts=clock.now,
				)
				if step["action"] == "bat_bell_ball":
					moved_ball = True
					self.assertNotEqual(engine_probe.state.bell_ball_spot, "desk_left")
					break
			self.assertTrue(moved_ball)

			ctrl.world.state.bell_ball_spot = engine_probe.state.bell_ball_spot
			ctrl.world.state.water_bowl_level = 90
			clock.advance(7200.0)
			ctrl.world.update_environment(12, "sunny", clock.now)
			self.assertLess(ctrl.world.state.water_bowl_level, 90)
			ctrl.save_state()

			# 重新載入同一個存檔，確認球位與水碗等世界物件延續存在
			audio2 = AudioEngine(
				playback_sink=RecordingSink(),
				rng=random.Random(81),
				enable_worker=False,
			)
			ctrl2 = CatController(
				storage=CatStorage(save_path),
				audio=audio2,
				speak_callback=lambda text, urgent=False: None,
				rng=random.Random(81),
				clock=clock,
				hour_provider=lambda: 12,
			)
			self.assertEqual(ctrl2.world.state.bell_ball_spot, engine_probe.state.bell_ball_spot)
			self.assertEqual(ctrl2.world.state.water_bowl_level, ctrl.world.state.water_bowl_level)
			ctrl2.shutdown()

			# 4. 日光位置推移＋毛皮溫差因果（太陽味／吹風微涼／隨時間回溫）
			ctrl.world.update_environment(12, "sunny", clock.now)
			self.assertEqual(ctrl.world.state.sunlight_spot, "desk_right")
			self.assertIn("陽光在書桌右邊", ctrl.get_panel_summary())
			ctrl.world.on_cat_visited_spot("desk_right", "sunny", clock.now)
			self.assertEqual(ctrl.world.state.cat_fur_temp, "sun_baked")
			pet_sun = ctrl.pet_cat("head")
			self.assertIn("太陽味", str(pet_sun["narration"]))

			ctrl.profile.preferences.weather_mode = "rainy"
			ctrl.world.update_environment(12, "rainy", clock.now)
			self.assertEqual(ctrl.world.state.outside_scene, "rain_window")
			ctrl.world.on_cat_visited_spot("window_sill", "rainy", clock.now)
			self.assertEqual(ctrl.world.state.cat_fur_temp, "cool_breeze")
			pet_cool = ctrl.pet_cat("head")
			self.assertIn("涼意", str(pet_cool["narration"]))

			clock.advance(650.0)
			self.assertEqual(ctrl.world.get_fur_sensation_note(clock.now), "")

			# 5. 「靜靜聽房間與窗外現況」應講出貓、碗量、球位與窗外天氣；舊版無 world 欄位也能安全讀取
			listen_res = ctrl.execute_menu_action("listen_room")
			listen_msg = str(listen_res["narration"])
			self.assertIn("麻糬", listen_msg)
			self.assertIn("鈴鐺球", listen_msg)
			self.assertIn("細雨", listen_msg)
			ctrl.shutdown()

			legacy_path = os.path.join(tmpdir, "legacy_no_world.json")
			storage_legacy = CatStorage(legacy_path)
			storage_legacy.save({
				"version": 1,
				"profile": ctrl.profile.to_dict(),
				"state": ctrl.personality.state.to_dict(),
			})
			ctrl_legacy = CatController(
				storage=storage_legacy,
				audio=AudioEngine(playback_sink=RecordingSink(), rng=random.Random(82), enable_worker=False),
				speak_callback=lambda text, urgent=False: None,
				rng=random.Random(82),
				clock=clock,
			)
			self.assertEqual(ctrl_legacy.world.state.food_bowl_level, 80)
			ctrl_legacy.shutdown()

	def test_v090_computer_world_upgrade(self) -> None:
		"""驗證 v0.9.0 四大方向升級：系統感測、領地移動與通知、伴讀與密碼防護、雙軌混音。"""
		with tempfile.TemporaryDirectory() as tmpdir:
			# 1. 方向 1：SystemSensorReader 感測 CPU 暖風、低電量、插電、USB、清空回收筒與休眠喚醒
			wall_clock = FakeClock(1_700_000_000.0)
			mono_clock = FakeClock(100.0)
			sensor_state = {
				"cpu": (900, 1000, 0),
				"power": (50, False),
				"recycle": 3,
				"drives": 0,
			}
			sensors = SystemSensorReader(
				wall_clock=wall_clock,
				mono_clock=mono_clock,
				cpu_probe=lambda: sensor_state["cpu"],  # type: ignore[return-value]
				power_probe=lambda: sensor_state["power"],  # type: ignore[return-value]
				recycle_probe=lambda: int(sensor_state["recycle"]),  # type: ignore[arg-type]
				drive_probe=lambda: int(sensor_state["drives"]),  # type: ignore[arg-type]
			)

			spoken: list[str] = []
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(90),
				clock=mono_clock,
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v090.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(90),
				clock=wall_clock,
				hour_provider=lambda: 12,
				system_sensors=sensors,
			)
			ctrl.adopt_cat("奶酪")
			spoken.clear()

			# 首次巡檢僅建立基準線，不誤報插拔事件
			self.assertIsNone(ctrl.poll_system_sensors(wall_clock.now))

			# CPU 高負載（busy = (1800-1000) + (200-0) - (1000-900) = 900 / 1000 = 90%）
			wall_clock.advance(20.0)
			mono_clock.advance(20.0)
			sensor_state["cpu"] = (1000, 1800, 200)
			cpu_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(cpu_ev)
			self.assertEqual(cpu_ev["event"], "cpu_warm")  # type: ignore[index]
			self.assertEqual(ctrl.personality.state.current_spot, "pc_vent")
			self.assertTrue(ctrl.world.state.pc_heat_warm)
			self.assertEqual(ctrl.world.state.cat_fur_temp, "vent_warm")
			pet_warm = ctrl.pet_cat("head")
			self.assertIn("散熱口", str(pet_warm["narration"]))

			# 筆電低電量警告
			wall_clock.advance(20.0)
			mono_clock.advance(20.0)
			sensor_state["cpu"] = (1950, 2800, 200)
			sensor_state["power"] = (15, False)
			bat_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(bat_ev)
			self.assertEqual(bat_ev["event"], "battery_low")  # type: ignore[index]

			# 插上電源線
			wall_clock.advance(10.0)
			mono_clock.advance(10.0)
			sensor_state["power"] = (15, True)
			plug_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(plug_ev)
			self.assertEqual(plug_ev["event"], "power_plugged")  # type: ignore[index]

			# 插入 USB 外接磁碟
			wall_clock.advance(10.0)
			mono_clock.advance(10.0)
			sensor_state["drives"] = 1 << 4
			usb_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(usb_ev)
			self.assertEqual(usb_ev["event"], "usb_connected")  # type: ignore[index]

			# 清空資源回收筒
			wall_clock.advance(10.0)
			mono_clock.advance(10.0)
			sensor_state["recycle"] = 0
			bin_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(bin_ev)
			self.assertEqual(bin_ev["event"], "recycle_bin_emptied")  # type: ignore[index]

			# 電腦休眠喚醒（wall 跳 600 秒而 mono 只過 5 秒）
			wall_clock.advance(600.0)
			mono_clock.advance(5.0)
			wake_ev = ctrl.poll_system_sensors(wall_clock.now)
			self.assertIsNotNone(wake_ev)
			self.assertEqual(wake_ev["event"], "sleep_wake")  # type: ignore[index]

			# 2. 方向 2：程式領地移動、檔案總管紙箱悶音與系統通知冷卻
			self.assertEqual(classify_app_category("explorer.exe", "下載"), "files")
			self.assertEqual(get_territory_for_category("files"), "cardboard_box")

			fg_files = ctrl.handle_foreground_change("explorer.exe", "文件")
			self.assertIsNotNone(fg_files)
			self.assertEqual(fg_files["target_spot"], "cardboard_box")  # type: ignore[index]
			self.assertEqual(fg_files["acoustic_env"], "enclosed")  # type: ignore[index]
			self.assertEqual(ctrl.personality.state.current_spot, "cardboard_box")

			wall_clock.advance(10.0)
			fg_browser = ctrl.handle_foreground_change("chrome.exe", "新聞網站")
			self.assertIsNotNone(fg_browser)
			self.assertEqual(fg_browser["target_spot"], "window_sill")  # type: ignore[index]
			self.assertEqual(ctrl.personality.state.current_spot, "window_sill")

			wall_clock.advance(10.0)
			fg_editor = ctrl.handle_foreground_change("Code.exe", "app.py")
			self.assertIsNotNone(fg_editor)
			self.assertEqual(fg_editor["target_spot"], "desk_left")  # type: ignore[index]

			# 系統通知觸發警覺，45 秒冷卻內不再重複觸發
			notif1 = ctrl.handle_system_notification("system", "新郵件")
			self.assertIsNotNone(notif1)
			self.assertEqual(notif1["event"], "system_notification")  # type: ignore[index]
			self.assertIsNone(ctrl.handle_system_notification("system", "第二封"))

			# 3. 方向 3：排除導覽鍵誤判、長文伴讀、密碼欄保護、軌跡連動禮物與日記
			rapid_triggered = False
			companion_triggered = False
			for _ in range(16):
				wall_clock.advance(0.15)
				res = ctrl.handle_raw_key(0x28, True)  # VK_DOWN 方向鍵
				if res and res.get("event") == "rapid_typing":
					rapid_triggered = True
				if res and res.get("event") == "reading_companion":
					companion_triggered = True
			self.assertFalse(rapid_triggered)
			self.assertTrue(companion_triggered)
			self.assertTrue(ctrl.context.is_user_reading(wall_clock.now))

			# 密碼欄與終端機下，踩鍵盤搗蛋必須被安全停用
			ctrl.handle_focus_change(True)
			self.assertIsNone(ctrl.trigger_mischief_event("keyboard_walk"))
			self.assertIsNone(ctrl.trigger_mischief_event("cup_push"))
			ctrl.handle_focus_change(False)

			wall_clock.advance(10.0)
			ctrl.handle_foreground_change("windowsterminal.exe", "PowerShell")
			self.assertFalse(ctrl.context.is_mischief_safe())
			self.assertIsNone(ctrl.trigger_mischief_event("keyboard_walk"))

			# 軌跡統計連動今日小日記與情境禮物權重
			ctrl.personality.record_habit_activity("editor")
			ctrl.personality.record_habit_activity("editor")
			diary_text = ctrl.read_daily_diary()
			self.assertIn("書桌前", diary_text)

			director = ChaosDirector(rng=random.Random(11))
			coding_gifts = [
				director.pick_contextual_gift({"editor": 10, "terminal": 5}, delete_count=0).gift_id
				for _ in range(25)
			]
			self.assertIn("caught_bug", coding_gifts)

			# 4. 方向 4：雙軌音訊佇列、下雨天雙軌並發、語音避讓與安全混音
			audio.stop_all()
			self.assertTrue(audio.play("purr_soft", position=(0.0, 0.2), gain_scale=1.0))
			self.assertTrue(audio.play_ambient_bed("soft_rain", position=(0.5, 2.2), gain_scale=0.45))
			self.assertEqual(audio._queue.qsize(), 1)
			self.assertEqual(audio._ambient_queue.qsize(), 1)

			audio.set_volume(1.0)
			pcm_normal = audio.render_stereo_pcm("soft_rain", RoomPosition(0.5, 2.2), apply_jitter=False, gain_scale=0.5)
			mono_clock.advance(0.1)
			audio.notify_speech_active(hold_seconds=2.0)
			pcm_ducked = audio.render_stereo_pcm("soft_rain", RoomPosition(0.5, 2.2), apply_jitter=False, gain_scale=0.5)
			l_norm, _, _ = _compute_channel_rms(pcm_normal)
			l_duck, _, _ = _compute_channel_rms(pcm_ducked)
			self.assertLess(l_duck, l_norm * 0.45)

			pcm_cat = audio.render_stereo_pcm("meow_happy", RoomPosition(-0.5, 0.4), apply_jitter=False)
			mixed = mix_stereo_pcm(pcm_cat, pcm_normal, gain_a=1.0, gain_b=0.6)
			_, _, mixed_peak = _compute_channel_rms(mixed)
			self.assertGreater(len(mixed), 0)
			self.assertLessEqual(mixed_peak, MAX_SAFE_PEAK + 0.02)

			ctrl.world.state.outside_scene = "rain_window"
			ctrl.listen_room()
			self.assertGreaterEqual(audio._ambient_queue.qsize(), 1)
			ctrl.shutdown()

	def test_v100_cute_companion_and_hundred_plus_living_events(self) -> None:
		"""驗證 v1.0.0 軟萌陪伴 5 大機制與 120 個不重複真實生活事件庫。"""
		# 1. 驗證生活事件庫超過 100 個（120 個）、ID/文案完全唯一、分類齊全、目標與音效皆合法
		self.assertGreaterEqual(get_living_event_count(), 100)
		self.assertEqual(len(LIVING_EVENT_CATALOG), 120)
		event_ids = [ev.event_id for ev in LIVING_EVENT_CATALOG]
		narrations = [ev.narration for ev in LIVING_EVENT_CATALOG]
		self.assertEqual(len(set(event_ids)), len(LIVING_EVENT_CATALOG))
		self.assertEqual(len(set(narrations)), len(LIVING_EVENT_CATALOG))

		categories = set()
		all_cues = set()
		for ev in LIVING_EVENT_CATALOG:
			categories.add(ev.category)
			self.assertIn(ev.target_spot, ROOM_SPOTS)
			self.assertIn("{name}", ev.narration)
			all_cues.add(ev.cue)
			if ev.move_cue:
				all_cues.add(ev.move_cue)
			if ev.followup_cue:
				all_cues.add(ev.followup_cue)
		self.assertEqual(len(categories), 8)

		# 連續 25 次挑選絕不重複，且可指定蠢萌分類
		selector = LivingEventSelector(history_size=25)
		rng = random.Random(100)
		picked_25 = [
			selector.select_event("morning_active", "sunny", 70, pc_heat_warm=True, rng=rng).event_id
			for _ in range(25)
		]
		self.assertEqual(len(set(picked_25)), 25)
		clumsy_ev = selector.select_event("morning_active", "sunny", 70, preferred_category="clumsy_cute", rng=rng)
		self.assertEqual(clumsy_ev.category, "clumsy_cute")

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_000_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(101),
				clock=clock,
				enable_worker=False,
			)
			# 確認所有生活事件與新軟萌音效都能安全渲染不爆音
			for cue in sorted(all_cues | {"trill_greet", "nose_boop", "clumsy_slip", "belly_flop", "wood_charm", "tuck_blanket"}):
				pcm = audio.render_stereo_pcm(cue, RoomPosition(0.0, 0.2), apply_jitter=False)
				_, _, peak = _compute_channel_rms(pcm)
				self.assertGreater(len(pcm), 0)
				self.assertLessEqual(peak, MAX_SAFE_PEAK + 0.02)

			save_path = os.path.join(tmpdir, "v100.json")
			ctrl = CatController(
				storage=CatStorage(save_path),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(101),
				clock=clock,
				hour_provider=lambda: 9,
				date_provider=lambda: "2026-12-17",
			)
			ctrl.adopt_cat("奶糖")
			spoken.clear()

			# 2. 觸發 120 生活事件（含反差蠢萌小出糗）並更新位置與故事摘要
			living_res = ctrl.trigger_living_event(preferred_category="clumsy_cute")
			self.assertEqual(living_res["event"], "living_event")
			self.assertEqual(living_res["category"], "clumsy_cute")
			self.assertIn("奶糖", str(living_res["narration"]))

			# 3. 碰碰鼻子親額頭：高親密度發動「布嚕嚕」＋記錄里程碑
			ctrl.personality.state.affinity = 45
			boop_res = ctrl.nose_boop()
			self.assertEqual(boop_res["outcome"], "nose_boop_sweet")
			self.assertEqual(boop_res["cue"], "trill_greet")
			self.assertTrue(any(m["id"] == "first_nose_boop" for m in ctrl.personality.state.memories))

			# 4. 情緒樹洞（悄悄話）：安慰低落情緒並賞 2 分鐘免費嚕肚肚！
			whisper_sad = ctrl.whisper_to_cat("今天寫程式好累好煩壓力好大")
			self.assertEqual(whisper_sad["tone"], "comfort")
			self.assertTrue(ctrl.personality.is_free_belly_active(clock.now))
			self.assertGreaterEqual(audio._ambient_queue.qsize(), 1)
			# 即使親密度沒到 80，免費特權期間摸肚子也不會兔兔踢踢！
			belly_res = ctrl.pet_cat("belly")
			self.assertEqual(belly_res["outcome"], "free_belly")

			whisper_happy = ctrl.whisper_to_cat("終於成功完成了好開心！")
			self.assertEqual(whisper_happy["tone"], "celebrate")
			self.assertTrue(any(m["id"] == "first_whisper" for m in ctrl.personality.state.memories))

			# 5. 聽得見的可愛配飾：開局素顏無配飾，從商店購買後才可輪流切換並持久化
			self.assertEqual(ctrl.profile.preferences.accessory, "none")
			ctrl.economy.state.coins = 1000
			self.assertTrue(ctrl.execute_shop_action("buy_accessory:silver_bell")["ok"])
			self.assertTrue(ctrl.execute_shop_action("buy_accessory:velvet_bow")["ok"])
			self.assertTrue(ctrl.execute_shop_action("buy_accessory:wood_charm")["ok"])
			self.assertEqual(ctrl.profile.preferences.accessory, "wood_charm")
			self.assertEqual(ctrl.cycle_accessory(), "none")
			self.assertEqual(ctrl.cycle_accessory(), "velvet_bow")
			self.assertEqual(ctrl.cycle_accessory(), "silver_bell")
			self.assertEqual(ctrl.profile.preferences.accessory, "silver_bell")

			# 6. 晚安小儀式與選單動作入口整合驗證
			gn_res = ctrl.say_good_night()
			self.assertEqual(gn_res["outcome"], "good_night")
			self.assertEqual(ctrl.personality.state.last_goodnight_date, "2026-12-17")

			daily_ids = [aid for aid, _lbl in ctrl.get_menu_actions("daily")]
			life_ids = [aid for aid, _lbl in ctrl.get_menu_actions("life")]
			self.assertIn("open_pet_dialog", daily_ids)
			self.assertIn("whisper_cat", daily_ids)
			self.assertIn("say_good_night", life_ids)
			self.assertIn("cycle_accessory", life_ids)
			self.assertTrue(ctrl.execute_menu_action("whisper_cat")["needs_whisper_prompt"])

			# 7. 喊停賣萌隨機演出驗證（不破壞 stopped_mischief 合約）
			director = ChaosDirector(rng=random.Random(2))
			cute_seen = False
			for _ in range(20):
				director.start_mischief("cup_push", clock.now)
				stop_res = director.shout_stop("奶糖", clock.now)
				self.assertEqual(stop_res["outcome"], "stopped_mischief")
				if stop_res.get("cute_innocent"):
					cute_seen = True
					self.assertEqual(stop_res["cue"], "belly_flop")
					break
			self.assertTrue(cute_seen)
			ctrl.shutdown()

	def test_v110_tiny_neural_brain_arcs_learning_and_sound_first(self) -> None:
		"""驗證 v1.1.0 超小神經貓腦、多階段連續微行為弧、線上制約學習與預設純聲音演戲。"""
		# 1. 微型神經網路推論與物理安全／狀態慣性檢驗
		net = TinyFelinePolicyNet()
		hungry_features = [0.95, 0.2, 0.7, 0.3, 0.2, 0.0, 0.2, 0.6, 0.4, 0.5, 0.4, 0.1, 0.1, 0.0, 0.85, 0.2]
		probs_hungry = net.forward(hungry_features, prev_intent="patrol_room", allow_mischief=True)
		self.assertGreater(probs_hungry["seek_food_water"], probs_hungry["deep_nap"])

		tired_features = [0.15, 0.95, 0.05, 0.2, 0.1, 0.0, 0.3, 0.6, 0.3, 0.5, 0.4, 0.6, 0.7, 0.2, 0.1, 0.1]
		probs_tired = net.forward(tired_features, prev_intent="warm_spot", allow_mischief=False)
		self.assertGreater(probs_tired["deep_nap"], probs_tired["solo_play"])
		self.assertLess(probs_tired["mischief_test"], 0.005)

		# 剛睡醒的狀態慣性應強烈抑制立刻暴衝搗蛋
		play_features = [0.1, 0.1, 0.9, 0.8, 0.7, 0.0, 0.1, 0.7, 0.9, 0.4, 0.5, 0.0, 0.2, 0.0, 0.8, 0.4]
		probs_after_nap = net.forward(play_features, prev_intent="deep_nap", allow_mischief=True)
		probs_after_patrol = net.forward(play_features, prev_intent="patrol_room", allow_mischief=True)
		self.assertLess(probs_after_nap["mischief_test"], probs_after_patrol["mischief_test"])

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_000_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(110),
				clock=clock,
				enable_worker=False,
			)
			save_path = os.path.join(tmpdir, "v110.json")
			ctrl = CatController(
				storage=CatStorage(save_path),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(110),
				clock=clock,
				hour_provider=lambda: 20,
				date_provider=lambda: "2026-12-17",
			)
			ctrl.adopt_cat("麻糬")
			spoken.clear()

			# 2. 預設為純聲音演戲（sound_first）：推進行為弧多階段只播 3D 聲音而不唸背景旁白
			self.assertEqual(ctrl.profile.preferences.ambient_narration_mode, "sound_first")
			ctrl._next_brain_arc_ts = clock.now + 10.0
			ctrl._next_ambient_ts = clock.now + 9999.0
			ctrl._next_world_step_ts = clock.now + 9999.0
			ctrl._next_care_check_ts = clock.now + 9999.0
			ctrl._next_gift_ts = clock.now + 9999.0
			ctrl._next_mischief_ts = clock.now + 9999.0
			ctrl._next_theater_ts = clock.now + 9999.0

			clock.advance(11.0)
			ev1 = ctrl.tick_background(clock.now)
			self.assertIsNotNone(ev1)
			self.assertEqual(ev1["event"], "brain_arc_step")  # type: ignore[index]
			self.assertEqual(spoken, [])
			self.assertGreater(audio._queue.qsize() + audio._ambient_queue.qsize(), 0)

			# 繼續推進讓同一個行為弧走到下一階段
			clock.advance(12.0)
			ev2 = ctrl.tick_background(clock.now)
			self.assertIsNotNone(ev2)
			self.assertEqual(ev2["event"], "brain_arc_step")  # type: ignore[index]
			self.assertEqual(spoken, [])

			# 切到 full_story 後，展開下一個行為弧的第一步便會講出背景短描述
			self.assertEqual(ctrl.cycle_ambient_narration_mode(), "full_story")
			spoken.clear()
			ctrl.brain.active_arc = None
			ctrl._next_brain_arc_ts = clock.now + 5.0
			clock.advance(6.0)
			ev_story = ctrl.tick_background(clock.now)
			self.assertIsNotNone(ev_story)
			self.assertEqual(ev_story["event"], "brain_arc_step")  # type: ignore[index]
			self.assertGreaterEqual(len(spoken), 1)
			self.assertEqual(ctrl.cycle_ambient_narration_mode(), "sound_first")

			# 3. 線上制約學習與存檔持久化
			probe_features = [0.2, 0.2, 0.8, 0.7, 0.4, 0.0, 0.3, 0.7, 0.5, 0.6, 0.4, 0.1, 0.2, 0.0, 0.3, 0.5]
			solicit_idx = INTENT_TO_INDEX["solicit_attention"]
			mischief_idx = INTENT_TO_INDEX["mischief_test"]
			prob_before = ctrl.brain.policy.forward(probe_features, online_weights=ctrl.brain.online_weights)["solicit_attention"]

			for _ in range(4):
				ctrl.brain.pending_reinforcement = None
				ctrl.brain.start_new_arc("麻糬", {"satiety": 80, "energy": 80, "mood": 70}, clock.now)
				ctrl.brain.pending_reinforcement.intent = "solicit_attention"  # type: ignore[union-attr]
				ctrl.brain.pending_reinforcement.features = list(probe_features)  # type: ignore[union-attr]
				ctrl.brain.pending_reinforcement.reinforced = False  # type: ignore[union-attr]
				ctrl.brain.on_user_interaction("treat", 20, clock.now + 5.0)
				clock.advance(6.0)

			prob_after = ctrl.brain.policy.forward(probe_features, online_weights=ctrl.brain.online_weights)["solicit_attention"]
			self.assertGreater(sum(ctrl.brain.online_weights[solicit_idx]), 0.5)
			self.assertGreater(prob_after, prob_before)

			# 被大喊不行或開啟專注時，mischief_test 權重會真實下降
			ctrl.brain.pending_reinforcement = None
			ctrl.brain.start_new_arc("麻糬", {"satiety": 80, "energy": 85, "mood": 70}, clock.now)
			ctrl.brain.pending_reinforcement.intent = "mischief_test"  # type: ignore[union-attr]
			ctrl.brain.pending_reinforcement.features = list(probe_features)  # type: ignore[union-attr]
			ctrl.brain.pending_reinforcement.reinforced = False  # type: ignore[union-attr]
			ctrl.brain.on_user_interaction("shout_stop", 20, clock.now + 2.0)
			self.assertLess(sum(ctrl.brain.online_weights[mischief_idx]), 0.0)

			learned_total = ctrl.brain.learned_event_count
			ctrl.save_state()
			ctrl.shutdown()

			# 關閉後重讀存檔，確認大腦權重與 24 小時作息記憶都留下來
			reloaded = CatController(
				storage=CatStorage(save_path),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: None,
				rng=random.Random(110),
				clock=clock,
				hour_provider=lambda: 20,
			)
			self.assertEqual(reloaded.brain.learned_event_count, learned_total)
			self.assertGreater(sum(reloaded.brain.online_weights[solicit_idx]), 0.5)
			self.assertGreater(reloaded.brain.hourly_interaction_ema[20], 0.25)

			# 4. 短期戒心餘韻、指數衰減與打盹中途打斷
			reloaded.personality.state.affinity = 30
			kick_res = reloaded.pet_cat("belly")
			self.assertEqual(kick_res["outcome"], "belly_kick")
			self.assertGreaterEqual(reloaded.brain.wariness, 0.40)

			guard_res = reloaded.pet_cat("head")
			self.assertEqual(guard_res["outcome"], "wary_guard")

			# 經過 20 分鐘後戒心大幅衰減，不再戒備
			clock.advance(1200.0)
			reloaded.brain.decay_drives(clock.now)
			self.assertLess(reloaded.brain.wariness, 0.15)

			# 打盹行為弧進行中呼叫貓咪，會回報剛睡醒被打斷
			reloaded.brain.active_arc = None
			reloaded.brain.start_new_arc(
				"麻糬",
				{"satiety": 80, "energy": 5, "mood": 65, "weather": "rainy", "hour": 14},
				clock.now,
			)
			reloaded.brain.active_arc.intent = "deep_nap"  # type: ignore[union-attr]
			reloaded.personality.state.tsundere = 10
			wake_call = reloaded.call_cat()
			self.assertEqual(wake_call.get("interrupted_intent"), "deep_nap")
			self.assertIsNone(reloaded.brain.active_arc)

			habits_txt = reloaded.read_brain_habits()
			self.assertIn("麻糬", habits_txt)
			self.assertIn("20 點", habits_txt)
			life_ids = [aid for aid, _lbl in reloaded.get_menu_actions("life")]
			self.assertIn("read_brain_habits", life_ids)
			self.assertIn("read_brain_habits", life_ids)
			reloaded.shutdown()

			# 5. 舊版不含 "brain" 鍵的 JSON 存檔仍可安全載入
			legacy_path = os.path.join(tmpdir, "legacy_v100.json")
			with open(save_path, "r", encoding="utf-8") as src:
				raw_data = src.read()
			import json
			parsed = json.loads(raw_data)
			parsed.pop("brain", None)
			with open(legacy_path, "w", encoding="utf-8") as dst:
				json.dump(parsed, dst)
			legacy_ctrl = CatController(
				storage=CatStorage(legacy_path),
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				speak_callback=lambda text, urgent=False: None,
				clock=clock,
			)
			self.assertEqual(legacy_ctrl.profile.name, "麻糬")
			self.assertEqual(legacy_ctrl.brain.learned_event_count, 0)
			legacy_ctrl.shutdown()

	def test_v111_studio_sound_pack_quality_and_multi_variants(self) -> None:
		"""驗證 v1.1.1 專業 CC0 音效庫：全 54 事件零缺檔、嚴格聲學 QA 把關與多變體輪播。"""
		import re
		sounds_dir = os.path.join(PLUGIN_PARENT, "nvdaCat", "sounds")
		audio_py = os.path.join(PLUGIN_PARENT, "nvdaCat", "audio_engine.py")
		with open(audio_py, "r", encoding="utf-8") as fp:
			expected_cues = set(re.findall(r'cue == "([a-z0-9_]+)"', fp.read()))
		self.assertEqual(len(expected_cues), 54)

		wav_files = sorted(fn for fn in os.listdir(sounds_dir) if fn.endswith(".wav"))
		have_cues = {fn[:-4] for fn in wav_files}
		self.assertEqual(expected_cues - have_cues, set())
		self.assertGreaterEqual(len(wav_files), 60)

		rms_by_file: dict[str, float] = {}
		zcr_by_file: dict[str, float] = {}
		for fn in wav_files:
			with wave.open(os.path.join(sounds_dir, fn), "rb") as wf:
				sr = wf.getframerate()
				ch = wf.getnchannels()
				sw = wf.getsampwidth()
				nf = wf.getnframes()
				samples = array.array("h")
				samples.frombytes(wf.readframes(nf))
			self.assertEqual(sr, 22050, fn)
			self.assertEqual(ch, 1, fn)
			self.assertEqual(sw, 2, fn)
			dur = nf / float(sr)
			self.assertTrue(0.15 <= dur <= 3.0, f"{fn} dur={dur}")

			n = len(samples)
			mean = sum(samples) / n
			rms = math.sqrt(sum((x - mean) ** 2 for x in samples) / n) / 32768.0
			peak = max(abs(x - mean) for x in samples) / 32768.0
			crest = peak / max(rms, 1e-6)
			zcr = sum(1 for i in range(1, n) if (samples[i - 1] >= 0) != (samples[i] >= 0)) / n
			dc = abs(mean) / 32768.0
			clipped = sum(1 for x in samples if abs(x) >= 32760)
			start_click = max(abs(x) for x in samples[: min(60, n)]) / 32768.0
			end_click = max(abs(x) for x in samples[-min(60, n) :]) / 32768.0
			rms_db = 20.0 * math.log10(max(rms, 1e-6))

			self.assertEqual(clipped, 0, f"{fn} clipped")
			self.assertLess(dc, 0.005, f"{fn} dc={dc}")
			self.assertLess(start_click, 0.03, f"{fn} start_click={start_click}")
			self.assertLess(end_click, 0.03, f"{fn} end_click={end_click}")
			self.assertTrue(1.8 <= crest <= 12.5, f"{fn} crest={crest}")
			self.assertTrue(-27.5 <= rms_db <= -15.5, f"{fn} rms_db={rms_db}")

			rms_by_file[fn] = rms
			zcr_by_file[fn] = zcr

		# 解決舊版缺陷：大呼嚕必須明顯比柔和呼嚕響亮，鍵盤不得為零過零率直流壞檔
		self.assertGreater(rms_by_file["purr_loud.wav"], rms_by_file["purr_soft.wav"] * 1.20)
		self.assertGreater(zcr_by_file["keyboard_patter.wav"], 0.01)

		# 驗證多變體載入、確定性查詢與防重複輪播
		engine = AudioEngine(sounds_dir=sounds_dir, playback_sink=RecordingSink(), rng=random.Random(111), enable_worker=False)
		pcm_det_1 = engine.render_stereo_pcm("meow_happy", RoomPosition(0.0, 0.5), apply_jitter=False)
		pcm_det_2 = engine.render_stereo_pcm("meow_happy", RoomPosition(0.0, 0.5), apply_jitter=False)
		self.assertEqual(pcm_det_1, pcm_det_2)
		self.assertEqual(len(engine._wav_variants_cache["meow_happy"]), 3)

		chosen_indices: list[int] = []
		for _ in range(10):
			engine._prepare_pitched_mono("meow_happy", 1.0, apply_jitter=True)
			chosen_indices.append(engine._last_variant_idx["meow_happy"])
		for i in range(1, len(chosen_indices)):
			self.assertNotEqual(chosen_indices[i], chosen_indices[i - 1])
		self.assertGreaterEqual(len(set(chosen_indices)), 2)
		engine.close()

	def test_individual_cat_personality_differentiation(self) -> None:
		"""驗證四層個性化系統：多維基因、舊存檔確定性、大腦先驗、基因錨點、語氣節奏與事件分化。"""
		from nvdaCat.cat_profile import CatProfile, HABIT_CATALOG, PET_ZONES, ROOM_SPOTS, ZONE_PREFERENCE_LEVELS
		from nvdaCat.chaos_director import ChaosDirector
		from nvdaCat.living_events import LivingEventSelector

		# 1. 多維先天基因抽卡、序列化還原與舊存檔確定性補齊
		cat_a = draw_random_cat("話癆橘", rng=random.Random(101), adopted_timestamp=500.0)
		cat_b = draw_random_cat("冷靜黑", rng=random.Random(202), adopted_timestamp=500.0)
		for cat in (cat_a, cat_b):
			self.assertIn(cat.habit_id, HABIT_CATALOG)
			self.assertEqual(cat.quirky_habit, HABIT_CATALOG[cat.habit_id].display_text)
			self.assertTrue(10 <= cat.talkative <= 95)
			self.assertTrue(10 <= cat.boldness <= 95)
			self.assertTrue(10 <= cat.gluttony <= 95)
			self.assertIn(cat.favorite_spot, ROOM_SPOTS)
			self.assertEqual(set(cat.zone_preferences.keys()), set(PET_ZONES))
			for pref in cat.zone_preferences.values():
				self.assertIn(pref, ZONE_PREFERENCE_LEVELS)
			self.assertTrue(-0.06 <= cat.voice_pitch_offset <= 0.06)

		restored_a = CatProfile.from_dict(cat_a.to_dict())
		self.assertEqual(restored_a.to_dict(), cat_a.to_dict())

		legacy_raw = {
			"name": "老貓",
			"breed_id": "calico",
			"voice_id": "adult",
			"quirky_habit": "喜歡躲在垃圾桶旁邊",
			"initial_playful": 52,
			"initial_clingy": 42,
			"initial_tsundere": 74,
		}
		legacy_1 = CatProfile.from_dict(legacy_raw)
		legacy_2 = CatProfile.from_dict(legacy_raw)
		self.assertEqual(legacy_1.habit_id, "trash_explorer")
		self.assertEqual(legacy_1.to_dict(), legacy_2.to_dict())

		# 2. 大腦先天先驗偏置（同樣環境特徵下，不同基因貓咪有不同行為傾向，且不污染 online_weights）
		foodie_profile = CatProfile(
			name="貪吃鬼",
			breed_id="orange_tabby",
			voice_id="adult",
			quirky_habit="耳朵最尖專門偷聽開袋聲",
			initial_playful=55,
			initial_clingy=60,
			initial_tsundere=25,
			habit_id="snack_radar",
			talkative=82,
			boldness=70,
			gluttony=92,
			favorite_spot="food_bowl",
			zone_preferences={"head": "like", "chin": "love", "back": "like", "belly": "love"},
		)
		window_profile = CatProfile(
			name="保全斑",
			breed_id="silver_tabby",
			voice_id="kitten",
			quirky_habit="超愛蹲在窗台當保全看小鳥",
			initial_playful=85,
			initial_clingy=45,
			initial_tsundere=40,
			habit_id="window_guard",
			talkative=50,
			boldness=86,
			gluttony=48,
			favorite_spot="window_sill",
			zone_preferences={"head": "love", "chin": "like", "back": "ticklish", "belly": "ticklish"},
		)
		shy_profile = CatProfile(
			name="膽小黑",
			breed_id="black_cat",
			voice_id="deep",
			quirky_habit="看到紙箱一定要整隻塞進去",
			initial_playful=35,
			initial_clingy=42,
			initial_tsundere=76,
			habit_id="box_hermit",
			talkative=26,
			boldness=24,
			gluttony=30,
			favorite_spot="cardboard_box",
			zone_preferences={"head": "like", "chin": "ticklish", "back": "love", "belly": "ticklish"},
		)

		foodie_brain = CatBrain(rng=random.Random(1), profile=foodie_profile)
		window_brain = CatBrain(rng=random.Random(1), profile=window_profile)
		shy_brain = CatBrain(rng=random.Random(1), profile=shy_profile)
		for b in (foodie_brain, window_brain, shy_brain):
			self.assertTrue(all(all(v == 0.0 for v in row) for row in b.online_weights))

		neutral_features = [0.45, 0.35, 0.65, 0.40, 0.45, 0.10, 0.35, 0.65, 0.50, 0.50, 0.45, 0.30, 0.20, 0.0, 0.40, 0.30]
		probs_foodie = foodie_brain.policy.forward(neutral_features, personality_bias=foodie_brain.personality_prior)
		probs_window = window_brain.policy.forward(neutral_features, personality_bias=window_brain.personality_prior)
		probs_shy = shy_brain.policy.forward(neutral_features, personality_bias=shy_brain.personality_prior)
		self.assertGreater(probs_foodie["seek_food_water"], probs_shy["seek_food_water"])
		self.assertGreater(probs_window["window_stalk"], probs_foodie["window_stalk"])
		self.assertGreater(probs_shy["deep_nap"], probs_window["deep_nap"])

		# 3. 彈性基因錨點：極端訓練後仍保留天生底色
		clock = FakeClock(10000.0)
		shy_engine = PersonalityEngine(shy_profile, rng=random.Random(7), clock=clock)
		for _ in range(50):
			shy_engine._drift_trait("tsundere", -2)
		self.assertGreaterEqual(shy_engine.state.tsundere, max(5, shy_profile.initial_tsundere - 32))

		foodie_engine = PersonalityEngine(foodie_profile, rng=random.Random(7), clock=clock)
		for _ in range(50):
			foodie_engine._drift_trait("tsundere", 2)
		self.assertLessEqual(foodie_engine.state.tsundere, min(99, foodie_profile.initial_tsundere + 38))

		# 4. 聲音節奏、語氣、四部位觸覺喜好與食量門檻分化
		foodie_engine.state.mood = 80
		shy_engine.state.mood = 80
		foodie_chat = foodie_engine.handle_chat(now_ts=clock())
		shy_chat = shy_engine.handle_chat(now_ts=clock())
		self.assertNotEqual(foodie_chat["cue"], shy_chat["cue"])
		self.assertNotEqual(foodie_chat["narration"], shy_chat["narration"])

		foodie_engine.state.pet_count = 0
		foodie_engine.state.pet_patience_limit = 5
		shy_engine.state.pet_count = 0
		shy_engine.state.pet_patience_limit = 5
		foodie_chin = foodie_engine.handle_pet("chin", now_ts=clock())
		shy_chin = shy_engine.handle_pet("chin", now_ts=clock())
		self.assertEqual(foodie_chin["zone_preference"], "love")
		self.assertEqual(foodie_chin.get("followup_cue"), "trill_greet")
		self.assertEqual(shy_chin["zone_preference"], "ticklish")
		self.assertEqual(shy_chin.get("followup_cue"), "tail_thump")

		# 肚子門檻與食量門檻分化
		foodie_engine.state.affinity = 70
		shy_engine.state.affinity = 70
		self.assertNotEqual(foodie_engine.handle_pet("belly", now_ts=clock())["outcome"], "belly_kick")
		self.assertEqual(shy_engine.handle_pet("belly", now_ts=clock())["outcome"], "belly_kick")

		foodie_engine.state.satiety = 82
		shy_engine.state.satiety = 82
		self.assertEqual(foodie_engine.handle_treat_bag(now_ts=clock())["outcome"], "dash_treat")
		self.assertEqual(shy_engine.handle_treat_bag(now_ts=clock())["outcome"], "too_full")

		foodie_engine.state.satiety = 32
		shy_engine.state.satiety = 32
		self.assertIsNotNone(foodie_engine.check_care_reminder())
		self.assertIsNone(shy_engine.check_care_reminder())

		# 5. 生活事件庫與房間活動依個性與最愛角落產生真實分流
		sel_win = LivingEventSelector()
		sel_food = LivingEventSelector()
		rng_win = random.Random(303)
		rng_food = random.Random(303)
		win_hits = sum(
			1
			for _ in range(90)
			if sel_win.select_event(
				"morning_active", "sunny", 70, rng=rng_win,
				category_weights={"window_outside": 3.2}, favorite_spot="window_sill",
			).category == "window_outside"
		)
		food_hits = sum(
			1
			for _ in range(90)
			if sel_food.select_event(
				"morning_active", "sunny", 70, rng=rng_food,
				category_weights={"food_water_daily": 3.2}, favorite_spot="food_bowl",
			).category == "food_water_daily"
		)
		self.assertGreater(win_hits, 20)
		self.assertGreater(food_hits, 20)

		chaos_win = ChaosDirector(rng=random.Random(404), clock=clock)
		chaos_box = ChaosDirector(rng=random.Random(404), clock=clock)
		win_spots = [
			chaos_win.pick_living_room_activity("desk_right", "morning_alert", 70, 70, favorite_spot="window_sill", boldness=85)["target_spot"]
			for _ in range(80)
		]
		box_spots = [
			chaos_box.pick_living_room_activity("desk_right", "morning_alert", 70, 70, favorite_spot="cardboard_box", boldness=25)["target_spot"]
			for _ in range(80)
		]
		self.assertGreater(win_spots.count("window_sill"), box_spots.count("window_sill"))
		self.assertGreater(box_spots.count("cardboard_box"), win_spots.count("cardboard_box"))

	def test_v120_rest_cycle_rich_arcs_fetch_and_lounge(self) -> None:
		"""驗證 v1.2.0 三階段升級：三態休息與門控、輕摸不驚醒、多劇本新意圖、邀玩與 3D 你丟我撿／放空模式。"""
		from nvdaCat.cat_brain import INTENT_IDS
		from nvdaCat.fetch_game import FETCH_TOYS
		from nvdaCat.personality_engine import PersonalityState

		# 1. 新意圖加在尾端不破壞前 10 個索引
		self.assertEqual(len(INTENT_IDS), 13)
		self.assertEqual(INTENT_IDS[10:], ("loaf_watch", "stretch_shift", "invite_play"))

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_050_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(120),
				clock=clock,
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v120.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(120),
				clock=clock,
				hour_provider=lambda: 15,
				date_provider=lambda: "2026-12-18",
			)
			ctrl.adopt_cat("圓圓")
			spoken.clear()

			# 2. 三態休息與門控：進入熟睡後不亂跑、不搗蛋，只播低調 rest_breath 且隨時間回精力
			ctrl.personality.state.energy = 30
			ctrl.personality.state.mode_until_ts = clock.now - 1.0
			sleep_ev = ctrl.tick_background(clock.now)
			self.assertIsNotNone(sleep_ev)
			self.assertEqual(sleep_ev["event"], "entered_sleep")  # type: ignore[index]
			self.assertEqual(ctrl.personality.get_activity_mode(clock.now), "sleeping")

			# 熟睡期間推進各項計時器，不應觸發搗蛋、世界步進或一般環境亂跑
			ctrl._next_mischief_ts = clock.now - 1.0
			ctrl._next_world_step_ts = clock.now - 1.0
			ctrl._next_ambient_ts = clock.now - 1.0
			ctrl._next_rest_breath_ts = clock.now - 1.0
			breath_ev = ctrl.tick_background(clock.now)
			self.assertIsNotNone(breath_ev)
			self.assertEqual(breath_ev["event"], "rest_breath")  # type: ignore[index]
			self.assertIsNone(ctrl.chaos.pending_mischief)

			# 熟睡時輕摸頭或背不會驚醒牠，搖零食袋才會喚醒
			pet_res = ctrl.pet_cat("head")
			self.assertEqual(pet_res["outcome"], "sleep_pet")
			self.assertFalse(pet_res.get("woke_up", False))
			self.assertEqual(ctrl.personality.get_activity_mode(clock.now), "sleeping")

			ctrl.personality.state.satiety = 40
			treat_res = ctrl.shake_treat_bag()
			self.assertTrue(treat_res.get("woke_up"))
			self.assertEqual(ctrl.personality.get_activity_mode(clock.now), "awake")

			# 再次睡覺後經過足夠時間回復精力並自然醒來
			ctrl.personality.state.energy = 50
			ctrl.personality.enter_rest_mode("sleeping", 900.0, clock.now)
			clock.advance(950.0)
			wake_ev = ctrl.tick_background(clock.now)
			self.assertIsNotNone(wake_ev)
			self.assertEqual(wake_ev["event"], "woke_up")  # type: ignore[index]
			self.assertGreater(ctrl.personality.state.energy, 75)

			# 3. 多劇本行為弧變體與主動邀玩雙向默契
			solo_scripts = {
				tuple(step.stage_name for step in ctrl.brain._build_arc_for_intent("solo_play", "圓圓", {}))
				for _ in range(18)
			}
			self.assertGreaterEqual(len(solo_scripts), 2)
			nap_scripts = {
				tuple(step.stage_name for step in ctrl.brain._build_arc_for_intent("deep_nap", "圓圓", {}))
				for _ in range(18)
			}
			self.assertGreaterEqual(len(nap_scripts), 2)

			invite_steps = ctrl.brain._build_arc_for_intent("invite_play", "圓圓", {})
			self.assertTrue(any(st.triggers_play_invite for st in invite_steps))
			ctrl.personality.start_play_invite(60.0, clock.now)
			self.assertIn("accept_play_invite", [aid for aid, _lbl in ctrl.get_menu_actions("daily")])
			accept_res = ctrl.execute_menu_action("accept_play_invite")
			self.assertEqual(accept_res["outcome"], "accepted_invite")
			self.assertFalse(ctrl.personality.has_active_play_invite(clock.now))

			# 4. 3D 你丟我撿小遊戲（切玩具、三方向 3D 投擲與連擊結算）
			fetch_res = ctrl.execute_menu_action("open_fetch_game")
			self.assertTrue(fetch_res.get("needs_fetch_dialog"))
			session = ctrl.create_fetch_session()
			t1_id, _t1_name = session.cycle_toy()
			self.assertIn(t1_id, FETCH_TOYS)
			for direction in ("left", "center", "right"):
				throw_out = session.throw(direction)
				self.assertIn(throw_out["outcome"], ("clean_return", "tsundere_drop", "clumsy_pounce", "treat_hint"))
				self.assertIn("throw_end_pos", throw_out)
			summary = ctrl.finish_fetch_session(session)
			self.assertIn("你丟我撿結束", summary)

			# 5. 跟牠一起窩著放空 5 分鐘模式
			lounge_start = ctrl.toggle_lounge_together(5)
			self.assertTrue(lounge_start["active"])
			self.assertEqual(ctrl.personality.get_activity_mode(clock.now), "lounging")
			clock.advance(10.0)
			lounge_tick = ctrl.tick_background(clock.now)
			self.assertIsNotNone(lounge_tick)
			self.assertEqual(lounge_tick["event"], "lounge_together_tick")  # type: ignore[index]
			clock.advance(305.0)
			lounge_done = ctrl.tick_background(clock.now)
			self.assertIsNotNone(lounge_done)
			self.assertEqual(lounge_done["event"], "lounge_together_done")  # type: ignore[index]

			# 舊存檔缺新欄位仍正常還原為 awake
			legacy_state = PersonalityState.from_dict({"mood": 70, "energy": 60}, ctrl.profile)
			self.assertEqual(legacy_state.activity_mode, "awake")
			ctrl.shutdown()

	def test_v130_multi_room_isolation_decor_and_performance(self) -> None:
		"""驗證 v1.3.0：桌面主房間 vs 次要房間、跨房隔音、重大通知穿透、串門子 AI、6 格點裝飾與 5x+ 效能。"""
		from nvdaCat.cat_profile import DECOR_CATALOG, ROOM_DECOR_SLOTS
		from nvdaCat.context_watcher import classify_room_id, is_desktop_window, is_self_addon_window
		from nvdaCat.world_state import RoomWorldState
		import time

		# 1. 桌面 vs 檔案總管 vs 電子貓自己面板辨識
		self.assertTrue(is_desktop_window("explorer.exe", "Program Manager", "Progman"))
		self.assertTrue(is_desktop_window("explorer.exe", "", "WorkerW"))
		self.assertFalse(is_desktop_window("explorer.exe", "下載", "CabinetWClass"))
		self.assertEqual(classify_room_id("explorer.exe", "Program Manager", "Progman"), "desktop_home")
		self.assertEqual(classify_room_id("explorer.exe", "下載", "CabinetWClass"), "room_files")
		self.assertEqual(classify_room_id("Code.exe", "app.py"), "room_editor")
		self.assertTrue(is_self_addon_window("NVDA 電子貓 — 麻糬"))
		self.assertTrue(is_self_addon_window("佈置主房間 — 麻糬"))

		# 2. behind_door 隔門濾波明顯比同房 intimate 悶且安靜
		real_sounds_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "globalPlugins", "nvdaCat", "sounds")
		perf_engine = AudioEngine(sounds_dir=real_sounds_dir, playback_sink=RecordingSink(), enable_worker=False)
		pcm_intimate = perf_engine.render_stereo_pcm("purr_loud", RoomPosition(0.0, 0.5), apply_jitter=False, acoustic_env="intimate")
		pcm_door = perf_engine.render_stereo_pcm("purr_loud", RoomPosition(0.0, 0.5), apply_jitter=False, acoustic_env="behind_door")
		rms_in, _, _ = _compute_channel_rms(pcm_intimate)
		rms_door, _, _ = _compute_channel_rms(pcm_door)
		self.assertLess(rms_door, rms_in * 0.65)

		# 3. 效能門檻檢驗：C 層級 audioop 渲染應遠低於 14ms（相較原本 69.56ms 超過 5 倍提速）
		t0 = time.perf_counter()
		for _ in range(10):
			perf_engine.render_stereo_pcm("purr_loud", RoomPosition(1.5, -0.8), apply_jitter=True, acoustic_env="room_reverb")
		avg_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0
		self.assertLess(avg_ms, 14.0)
		perf_engine.close()

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_100_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(130),
				clock=clock,
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v130.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(130),
				clock=clock,
				hour_provider=lambda: 11,
				date_provider=lambda: "2026-12-18",
			)
			ctrl.adopt_cat("豆花")
			audio._drain_queue()
			audio._drain_ambient_queue()
			spoken.clear()

			# 打開電子貓自己面板不應改變所在房間
			ctrl.handle_foreground_change("Code.exe", "main.py")
			self.assertEqual(ctrl.world.state.user_room_id, "room_editor")
			self.assertEqual(ctrl.world.state.cat_room_id, "desktop_home")
			ctrl.handle_foreground_change("nvda.exe", "NVDA 電子貓 — 豆花")
			self.assertEqual(ctrl.world.state.user_room_id, "room_editor")

			# 4. 異房靜音門控：人在 Code.exe 而貓留在桌面主房間時，一般事件與行為弧不輸出聲音
			audio._drain_queue()
			audio._drain_ambient_queue()
			spoken.clear()
			ev_quiet = ctrl.trigger_living_event(now_ts=clock.now, speak_via_ambient=True)
			self.assertFalse(ev_quiet["audible"])
			self.assertEqual(audio._queue.qsize(), 0)
			self.assertEqual(audio._ambient_queue.qsize(), 0)
			self.assertEqual(spoken, [])

			# 重大通知（極餓 <= 20 或送禮物）仍可跨房穿透！
			ctrl.personality.state.satiety = 15
			ctrl._next_care_check_ts = clock.now - 1.0
			ctrl._last_care_reminder_ts = clock.now - 1000.0
			care_ev = ctrl.tick_background(clock.now)
			self.assertIsNotNone(care_ev)
			self.assertEqual(care_ev["event"], "care_reminder")  # type: ignore[index]
			self.assertEqual(care_ev["acoustic_env"], "behind_door")  # type: ignore[index]
			self.assertGreater(audio._queue.qsize(), 0)
			self.assertGreaterEqual(len(spoken), 1)
			ctrl.personality.state.satiety = 80
			audio._drain_queue()
			spoken.clear()

			# 5. 跨房呼叫／搖零食袋把貓召喚進次要房間，與房門模式開關
			ctrl.shake_treat_bag()
			self.assertEqual(ctrl.world.state.cat_room_id, "room_editor")
			self.assertTrue(ctrl.world.is_same_room())

			# 關房門會讓貓回到桌面主房間且不再自己進來
			self.assertEqual(ctrl.toggle_door_mode(), "closed")
			leave_ev = ctrl.world.evaluate_room_visit(
				clock.now, "closed", "awake", 80, 80, clock.now, 80,
			)
			self.assertIsNotNone(leave_ev)
			self.assertEqual(leave_ev["event"], "cat_returned_home")  # type: ignore[index]
			self.assertEqual(ctrl.world.state.cat_room_id, "desktop_home")

			# 開留門縫並推進冷卻後，貓咪可自行推門進入次要視窗
			self.assertEqual(ctrl.toggle_door_mode(), "ajar")
			ctrl.world.state.visit_cooldown_until_ts = 0.0
			entered = None
			for _ in range(25):
				entered = ctrl.world.evaluate_room_visit(
					clock.now + 400.0, "ajar", "awake", 90, 85, clock.now - 300.0, 80,
				)
				if entered is not None:
					break
			self.assertIsNotNone(entered)
			self.assertEqual(entered["event"], "cat_entered_room")  # type: ignore[index]

			# 切回 Windows 桌面主房間，觸發推門回家切片
			ctrl.world.move_cat_to_room("desktop_home", clock.now)
			clock.advance(10.0)
			home_ev = ctrl.handle_foreground_change("explorer.exe", "Program Manager", "Progman")
			self.assertIsNotNone(home_ev)
			self.assertTrue(home_ev.get("entered_home_room"))  # type: ignore[union-attr]

			# 6. 主房間分區格點、白手起家開局（2 格＋破紙箱）、擴建購置裝飾與 3D 導覽
			self.assertEqual(len(ROOM_DECOR_SLOTS), 12)
			self.assertEqual(len(DECOR_CATALOG), 16)
			data_start = ctrl.get_decor_menu_data()
			self.assertEqual(len(data_start["slots"]), 2)  # type: ignore[arg-type]
			self.assertEqual(len(data_start["decors"]), 16)  # type: ignore[arg-type]

			ctrl.economy.state.coins = 10000
			self.assertTrue(ctrl.execute_shop_action("buy_zone:sunny_window")["ok"])
			self.assertTrue(ctrl.execute_shop_action("buy_zone:cozy_living")["ok"])
			self.assertTrue(ctrl.execute_shop_action("buy_decor:plush_blanket_nest")["ok"])
			data = ctrl.get_decor_menu_data()
			self.assertEqual(len(data["slots"]), 7)  # type: ignore[arg-type]

			placed = ctrl.place_room_decor("center_floor", "plush_blanket_nest")
			self.assertTrue(placed["ok"])
			self.assertEqual(ctrl.world.state.placed_decor["center_floor"], "plush_blanket_nest")
			cleared = ctrl.place_room_decor("right_wall", "")
			self.assertTrue(cleared["ok"])
			self.assertNotIn("right_wall", ctrl.world.state.placed_decor)

			decor_act = ctrl.world.pick_decor_activity("豆花")
			self.assertIsNotNone(decor_act)
			self.assertIn("pos", decor_act)  # type: ignore[operator]
			scan_list = ctrl.scan_main_room()
			self.assertEqual(len(scan_list), 7)

			legacy_world = RoomWorldState.from_dict({"food_bowl_level": 60})
			self.assertEqual(legacy_world.user_room_id, "desktop_home")
			self.assertEqual(legacy_world.cat_room_id, "desktop_home")
			self.assertEqual(len(legacy_world.placed_decor), 1)
			ctrl.shutdown()

	def test_v131_desktop_audio_stability_and_bugfixes(self) -> None:
		"""驗證 v1.3.1：WASAPI 停流與雙執行緒安全、桌面與工作列隔離、冷卻同步、無鎖感測與選單去重。"""
		import threading
		import nvdaCat.audio_engine as audio_mod
		from nvdaCat.context_watcher import is_desktop_window, is_transient_shell_window

		# 1. _NvwavePlaybackSink.play() 必須依序呼叫 feed -> idle -> stop，並傳遞設定的 outputDevice
		call_log: list[tuple[str, object]] = []

		class FakeWavePlayer:
			DEFAULT_DEVICE_KEY = "default"

			def __init__(self, channels, samplesPerSec, bitsPerSample, outputDevice="default", wantDucking=True, purpose=None):
				call_log.append(("init", (channels, samplesPerSec, bitsPerSample, outputDevice, wantDucking, purpose)))

			def feed(self, data):
				call_log.append(("feed", len(data)))

			def idle(self):
				call_log.append(("idle", None))

			def stop(self):
				call_log.append(("stop", None))

			def close(self):
				call_log.append(("close", None))

		fake_nvwave = types.SimpleNamespace(
			WavePlayer=FakeWavePlayer,
			AudioPurpose=types.SimpleNamespace(SOUNDS="SOUNDS"),
		)
		fake_config = types.SimpleNamespace(conf={"audio": {"outputDevice": "Headphones"}})
		saved_nvwave = sys.modules.get("nvwave")
		saved_config = sys.modules.get("config")
		try:
			sys.modules["nvwave"] = fake_nvwave  # type: ignore[assignment]
			sys.modules["config"] = fake_config  # type: ignore[assignment]
			sink = audio_mod._NvwavePlaybackSink(22050)
			sink.play(b"\x01\x00\x02\x00")
			sink.close()
		finally:
			if saved_nvwave is None:
				sys.modules.pop("nvwave", None)
			else:
				sys.modules["nvwave"] = saved_nvwave
			if saved_config is None:
				sys.modules.pop("config", None)
			else:
				sys.modules["config"] = saved_config

		self.assertEqual(call_log[0], ("init", (2, 22050, 16, "Headphones", False, "SOUNDS")))
		self.assertEqual([c[0] for c in call_log[1:]], ["feed", "idle", "stop", "close"])

		# 2. 雙背景播音執行緒並發寫入與 close() 先停流再結束
		with tempfile.TemporaryDirectory() as tmpdir:
			clock = FakeClock(1_700_200_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			engine = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(131),
				clock=clock,
				enable_worker=True,
			)
			errors: list[Exception] = []

			def stress_worker(is_ambient: bool) -> None:
				try:
					for idx in range(12):
						if is_ambient:
							engine.play_ambient_bed("fountain_water", position=(-1.2, -1.6), gain_scale=0.34)
						else:
							engine.play("trill_greet", position=(0.0, 0.5))
						clock.advance(0.02)
				except Exception as exc:
					errors.append(exc)

			t1 = threading.Thread(target=stress_worker, args=(False,))
			t2 = threading.Thread(target=stress_worker, args=(True,))
			t1.start()
			t2.start()
			t1.join()
			t2.join()
			self.assertEqual(errors, [])

			# 驗證 play_ambient_bed 1.5 秒內同音效去重與佇列最多留 1 筆
			no_worker_engine = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				ambient_playback_sink=RecordingSink(),
				clock=clock,
				enable_worker=False,
			)
			self.assertTrue(no_worker_engine.play_ambient_bed("fountain_water"))
			self.assertFalse(no_worker_engine.play_ambient_bed("fountain_water"))
			clock.advance(2.0)
			self.assertTrue(no_worker_engine.play_ambient_bed("fountain_water"))
			self.assertEqual(no_worker_engine._ambient_queue.qsize(), 1)
			no_worker_engine.close()

			# Python 3.13 (audioop=None) 路徑快取與 behind_door 衰減
			orig_audioop = audio_mod.audioop
			try:
				audio_mod.audioop = None  # type: ignore[assignment]
				py_engine = AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), enable_worker=False)
				pcm1 = py_engine.render_stereo_pcm("purr_soft", RoomPosition(0.0, 0.5), apply_jitter=False)
				pcm2 = py_engine.render_stereo_pcm("purr_soft", RoomPosition(0.0, 0.5), apply_jitter=False)
				self.assertGreater(len(pcm1), 0)
				self.assertEqual(pcm1, pcm2)
				self.assertGreaterEqual(len(py_engine._render_cache), 1)
				mov_in = py_engine.render_moving_stereo_pcm("paw_steps", RoomPosition(0.0, 0.5), RoomPosition(0.5, 0.5), apply_jitter=False, acoustic_env="intimate")
				mov_door = py_engine.render_moving_stereo_pcm("paw_steps", RoomPosition(0.0, 0.5), RoomPosition(0.5, 0.5), apply_jitter=False, acoustic_env="behind_door")
				rms_in, _, _ = _compute_channel_rms(mov_in)
				rms_door, _, _ = _compute_channel_rms(mov_door)
				self.assertLess(rms_door, rms_in * 0.55)
				py_engine.close()
			finally:
				audio_mod.audioop = orig_audioop

			engine.close()
			self.assertTrue(main_sink.stopped)
			self.assertTrue(ambient_sink.stopped)
			self.assertTrue(main_sink.closed)
			self.assertTrue(ambient_sink.closed)

		# 3. 系統殼層過濾與桌面切換去重、冷卻同步、異房停底噪、連續前景合併
		self.assertTrue(is_desktop_window("explorer.exe", "Desktop", "DesktopBackgroundClass"))
		self.assertTrue(is_transient_shell_window("explorer.exe", "", "Shell_TrayWnd"))
		self.assertTrue(is_transient_shell_window("explorer.exe", "通知區域", "NotifyIconOverflowWindow"))
		self.assertTrue(is_transient_shell_window("SearchHost.exe", "搜尋"))
		self.assertFalse(is_transient_shell_window("explorer.exe", "下載", "CabinetWClass"))
		self.assertFalse(is_transient_shell_window("explorer.exe", "Program Manager", "Progman"))

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_200_000.0)
			main_sink = RecordingSink()
			ambient_sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=main_sink,
				ambient_playback_sink=ambient_sink,
				rng=random.Random(131),
				clock=clock,
				enable_worker=False,
			)
			lock_probe_results: list[bool] = []

			class LockCheckingSensors:
				def poll_events(self):
					# 驗證執行 Win32 系統感測時沒有持有 CatController._lock
					def check_from_other_thread() -> None:
						acquired = ctrl._lock.acquire(blocking=False)
						if acquired:
							ctrl._lock.release()
						lock_probe_results.append(acquired)

					checker = threading.Thread(target=check_from_other_thread)
					checker.start()
					checker.join()
					snap = types.SimpleNamespace(cpu_load_pct=10.0, recycle_bin_items=0)
					return snap, []

			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v131.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(131),
				clock=clock,
				hour_provider=lambda: 11,
				date_provider=lambda: "2026-12-18",
				system_sensors=LockCheckingSensors(),  # type: ignore[arg-type]
			)
			ctrl.adopt_cat("奶昔")
			ctrl.personality.move_to_spot("window_sill")
			audio._drain_queue()
			audio._drain_ambient_queue()

			# 切到編輯器（貓跳到 desk_left）後再切回桌面，貓咪保留在原本的 desk_left，不會被誤搬進 cardboard_box
			ctrl.handle_foreground_change("Code.exe", "main.py")
			self.assertEqual(ctrl.personality.state.current_spot, "desk_left")
			clock.advance(10.0)
			home_ev = ctrl.handle_foreground_change("explorer.exe", "Program Manager", "Progman")
			self.assertIsNotNone(home_ev)
			self.assertTrue(home_ev.get("entered_home_room"))  # type: ignore[union-attr]
			self.assertEqual(home_ev.get("target_spot"), "desk_left")  # type: ignore[union-attr]
			self.assertNotEqual(ctrl.personality.state.current_spot, "cardboard_box")
			self.assertEqual(ctrl.personality.ensure_today_diary().app_activity.get("files", 0), 0)

			# 25 秒內（>=8 秒但 <25 秒）來回切出又切回桌面，不會重複播回家音效
			clock.advance(10.0)
			ctrl.handle_foreground_change("Code.exe", "main.py")
			clock.advance(10.0)
			audio._drain_queue()
			audio._drain_ambient_queue()
			second_home = ctrl.handle_foreground_change("explorer.exe", "Program Manager", "Progman")
			self.assertIsNone(second_home)
			self.assertEqual(audio._queue.qsize(), 0)
			self.assertEqual(audio._ambient_queue.qsize(), 0)

			# 工作列等暫態殼層不會改變房間，且 2 秒內切進新軟體（8 秒冷卻內）仍同步 user_room_id 並停掉底噪
			self.assertIsNone(ctrl.handle_foreground_change("explorer.exe", "工作列", "Shell_TrayWnd"))
			self.assertEqual(ctrl.world.state.user_room_id, "desktop_home")
			clock.advance(2.0)
			ambient_sink.stopped = False
			ctrl.handle_foreground_change("chrome.exe", "文件")
			self.assertEqual(ctrl.world.state.user_room_id, "room_browser")
			self.assertTrue(ambient_sink.stopped)

			# drain_pending_events 合併同批多筆 fg 只處理最後一筆
			clock.advance(20.0)
			ctrl.enqueue_foreground_change("Code.exe", "a.py")
			ctrl.enqueue_foreground_change("chrome.exe", "b.html")
			ctrl.enqueue_foreground_change("windowsterminal.exe", "PS")
			self.assertEqual(ctrl.drain_pending_events(), 3)
			self.assertEqual(ctrl.world.state.user_room_id, "room_terminal")

			# tick_background 呼叫系統感測時不得持有 _lock
			ctrl._next_sensor_poll_ts = clock.now - 1.0
			ctrl.tick_background(clock.now)
			self.assertEqual(lock_probe_results, [True])

			# 放空模式啟用時，每日選單不出現重複項，關閉時呼叫 stop_ambient
			ctrl.toggle_lounge_together(5)
			daily_ids = [aid for aid, _lbl in ctrl.get_menu_actions("daily")]
			self.assertEqual(daily_ids.count("toggle_lounge_together"), 1)
			ambient_sink.stopped = False
			ctrl.toggle_lounge_together(5)
			self.assertTrue(ambient_sink.stopped)
			ctrl.shutdown()

	def test_v140_shop_economy_room_expansion_and_save_migration(self) -> None:
		"""驗證 v1.4.0：白手起家開局、打字/番茄鐘/陪伴金幣平衡、商店買賣、分區擴建、三分頁與安全存檔遷移。"""
		from nvdaCat.economy import ROOM_ZONE_ORDER

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_200_000.0)
			date_box = ["2026-12-18"]
			audio = AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), rng=random.Random(140), clock=clock, enable_worker=False)
			save_path = os.path.join(tmpdir, "v140_save.json")
			ctrl = CatController(
				storage=CatStorage(save_path),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(140),
				clock=clock,
				hour_provider=lambda: 14,
				date_provider=lambda: date_box[0],
			)
			ctrl.adopt_cat("阿財")
			spoken.clear()

			# 1. 白手起家開局驗證：0 金幣、1 區 2 格、書桌下只有 1 個破舊小紙箱、無付費配飾與玩具
			self.assertEqual(ctrl.economy.state.coins, 0)
			self.assertEqual(ctrl.economy.state.unlocked_zones, ["desk_corner"])
			self.assertEqual(ctrl.economy.get_unlocked_slot_ids(), ["desk_side", "under_desk"])
			self.assertEqual(ctrl.world.state.placed_decor, {"under_desk": "starter_box"})
			self.assertEqual(ctrl.profile.preferences.accessory, "none")
			self.assertEqual(ctrl.economy.state.owned_decors, ["starter_box"])
			self.assertEqual(ctrl.economy.state.owned_accessories, [])

			# 2. 打字賺金幣：導覽鍵與同鍵連按 >4 下不給錢，正常輪流打字依分段遞減並受日上限 90 限制
			for _ in range(120):
				ctrl.handle_raw_key(0x25, True)  # Left arrow
			self.assertEqual(ctrl.economy.state.coins, 0)

			for _ in range(70):
				ctrl.handle_raw_key(0x41, True)  # 一直按住 A 不放
			self.assertEqual(ctrl.economy.state.coins, 0)

			# 有效交替打字 60 下 -> 第一段 4 金幣
			for i in range(60):
				ctrl.handle_raw_key(0x41 if i % 2 == 0 else 0x42, True)
			self.assertEqual(ctrl.economy.state.coins, 4)
			self.assertEqual(ctrl.economy.state.daily_typing_coins, 4)

			# 繼續大量有效打字直衝今日打字上限 90
			for i in range(3500):
				ctrl.handle_raw_key(0x43 + (i % 10), True)
			self.assertEqual(ctrl.economy.state.daily_typing_coins, 90)
			self.assertEqual(ctrl.economy.state.coins, 90)

			# 3. 陪工番茄鐘：前 3 次滿額 +30 金幣，第 4 次減為 +5 金幣
			for expected_gain in (30, 30, 30, 5):
				ctrl.toggle_pomodoro(25)
				clock.advance(25 * 60 + 2)
				ev = ctrl.tick_background(clock.now)
				self.assertIsNotNone(ev)
				self.assertEqual(ev["event"], "pomodoro_done")  # type: ignore[index]
				self.assertEqual(ev["coins_gained"], expected_gain)  # type: ignore[index]
			self.assertEqual(ctrl.economy.state.coins, 185)

			# 4. 陪伴時間賺金幣：在線每 10 分鐘結算（含心情加成），離線超過 15 分鐘有單次與每日 24 上限
			ctrl.personality.state.mood = 85
			before_online = ctrl.economy.state.coins
			clock.advance(600.0)
			ctrl.tick_background(clock.now)
			self.assertGreaterEqual(ctrl.economy.state.coins - before_online, 4)

			before_offline = ctrl.economy.state.coins
			clock.advance(72 * 3600.0)
			ctrl.tick_background(clock.now)
			self.assertEqual(ctrl.economy.state.coins - before_offline, 24)

			# 5. 日常照顧與小遊戲每日首獎勵上限 25
			date_box[0] = "2026-12-19"
			ctrl.personality.state.satiety = 20
			feed_res = ctrl.feed_meal()
			self.assertEqual(feed_res["coins_gained"], 4)
			feed_res_2 = ctrl.feed_meal()
			self.assertNotIn("coins_gained", feed_res_2)
			ctrl.personality.state.litter_cleanliness = 40
			care_res = ctrl.care_routine()
			self.assertEqual(care_res["coins_gained"], 4)

			# 6. 商店購買、金幣不足阻擋、自動擺放裝飾、設施升級真實減緩消耗與消耗品效果
			ctrl.economy.state.coins = 100
			poor_zone = ctrl.execute_shop_action("buy_zone:sunny_window")
			self.assertFalse(poor_zone["ok"])
			self.assertIn("還差", str(poor_zone["narration"]))

			# 買入門裝飾「桌邊小劍麻抓墊」(180)
			ctrl.economy.state.coins = 500
			buy_mat = ctrl.execute_shop_action("buy_decor:mini_sisal_mat")
			self.assertTrue(buy_mat["ok"])
			self.assertEqual(buy_mat["auto_slot"], "desk_side")
			self.assertEqual(ctrl.world.state.placed_decor["desk_side"], "mini_sisal_mat")
			self.assertGreaterEqual(
				ctrl.economy.calculate_comfort_score(ctrl.world.state.placed_decor.values()),
				6,
			)

			# 測試設施升級確實減緩水碗蒸發與飽足消耗
			ctrl.economy.state.coins = 5000
			self.assertTrue(ctrl.execute_shop_action("upgrade_facility:water")["ok"])
			self.assertTrue(ctrl.execute_shop_action("upgrade_facility:water")["ok"])
			self.assertAlmostEqual(ctrl.economy.get_facility_decay_factor("water"), 0.40)

			# 測試購買與使用 4 種消耗品
			ctrl.economy.state.coins = 1000
			for cid in ("freeze_dried_snack", "premium_tuna_can", "fresh_catnip_pack", "scratcher_refill"):
				self.assertTrue(ctrl.execute_shop_action(f"buy_consumable:{cid}")["ok"])

			daily_ids = [aid for aid, _lbl in ctrl.get_menu_actions("daily")]
			self.assertIn("use_consumable:premium_tuna_can", daily_ids)

			ctrl.world.state.scratcher_wear = 80
			ctrl.execute_menu_action("use_consumable:scratcher_refill")
			self.assertEqual(ctrl.world.state.scratcher_wear, 0)

			ctrl.personality.state.satiety = 30
			ctrl.execute_menu_action("use_consumable:premium_tuna_can")
			self.assertEqual(ctrl.personality.state.satiety, 100)

			ctrl.execute_menu_action("use_consumable:fresh_catnip_pack")
			self.assertTrue(ctrl.personality.is_catnip_active(clock.now))

			# 7. 分區房間擴建順序與格數成長（2 -> 4 -> 7 -> 9 -> 12）
			ctrl.economy.state.coins = 30000
			# 跳過前置購買應被阻擋
			skip_res = ctrl.execute_shop_action("buy_zone:cozy_living")
			self.assertFalse(skip_res["ok"])
			expected_counts = [("sunny_window", 4), ("cozy_living", 7), ("dining_nook", 9), ("sun_balcony", 12)]
			for zid, expected_slots in expected_counts:
				self.assertTrue(ctrl.execute_shop_action(f"buy_zone:{zid}")["ok"])
				self.assertEqual(len(ctrl.economy.get_unlocked_slot_ids()), expected_slots)
				self.assertEqual(len(ctrl.scan_main_room()), expected_slots)
			self.assertEqual(len(ctrl.economy.state.unlocked_zones), len(ROOM_ZONE_ORDER))

			# 8. 三分頁結構與帳本資訊
			shop_items = ctrl.get_shop_menu_items()
			self.assertEqual(shop_items[0][0], "shop_wallet_info")
			wallet_res = ctrl.execute_menu_action("shop_wallet_info")
			self.assertTrue(wallet_res["ok"])
			self.assertIn("5/5 區", str(wallet_res["narration"]))
			self.assertIn("金幣", ctrl.get_panel_summary())
			ctrl.shutdown()

			# 9. v1 -> v2 安全存檔遷移（保留名字/天數/親密度/日記，備份 .v1.bak.json，房間與經濟重設起手）
			v1_path = os.path.join(tmpdir, "legacy_v1.json")
			v1_storage = CatStorage(v1_path)
			v1_storage.save({
				"version": 1,
				"profile": {
					"name": "元老橘",
					"breed_id": "orange_tabby",
					"voice_id": "adult",
					"quirky_habit": "喜歡蹲在書桌角落",
					"initial_playful": 60,
					"initial_clingy": 60,
					"initial_tsundere": 30,
					"preferences": {"accessory": "silver_bell", "narration_enabled": True},
				},
				"state": {
					"mood": 88,
					"affinity": 77,
					"companionship_days": 14,
					"unlocked_furniture": ["bell_ball", "cardboard_maze"],
					"placed_furniture": ["bell_ball"],
					"memories": [{"id": "adopted", "date": "2026-12-01", "title": "領養日"}],
				},
				"world": {
					"food_bowl_level": 75,
					"placed_decor": {"front_window": "window_hammock"},
					"unlocked_decor": ["window_hammock"],
				},
			})
			ctrl_v1 = CatController(
				storage=v1_storage,
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				clock=clock,
			)
			self.assertEqual(ctrl_v1.profile.name, "元老橘")
			self.assertEqual(ctrl_v1.personality.state.companionship_days, 14)
			self.assertEqual(ctrl_v1.personality.state.affinity, 77)
			self.assertEqual(ctrl_v1.economy.state.coins, 0)
			self.assertEqual(ctrl_v1.economy.state.unlocked_zones, ["desk_corner"])
			self.assertEqual(ctrl_v1.world.state.placed_decor, {"under_desk": "starter_box"})
			self.assertEqual(ctrl_v1.profile.preferences.accessory, "none")
			self.assertTrue(os.path.exists(os.path.join(tmpdir, "legacy_v1.v1.bak.json")))
			ctrl_v1.shutdown()

			# 10. 未來擴充相容性（v2+ 存檔只增不刪，未知欄位與未知 ID 完整保留不洗檔）
			v2_future_path = os.path.join(tmpdir, "future_v2.json")
			v2_storage = CatStorage(v2_future_path)
			v2_storage.save({
				"version": 3,
				"schema_version": 3,
				"future_top_feature": {"enabled": True, "tier": 9},
				"profile": {
					"name": "未來貓",
					"breed_id": "calico",
					"voice_id": "adult",
					"quirky_habit": "愛看窗外",
					"initial_playful": 50,
					"initial_clingy": 50,
					"initial_tsundere": 50,
				},
				"state": {
					"mood": 80,
					"affinity": 55,
					"future_cat_badge": "star_explorer",
				},
				"world": {
					"food_bowl_level": 90,
					"placed_decor": {"under_desk": "starter_box", "future_loft_slot": "future_neon_bed"},
					"unlocked_decor": ["starter_box", "future_neon_bed"],
					"future_world_weather": "aurora",
				},
				"economy": {
					"coins": 4321,
					"total_coins_earned": 9999,
					"unlocked_zones": ["desk_corner", "sunny_window", "sky_attic"],
					"owned_decors": ["starter_box", "future_neon_bed"],
					"future_vip_points": 88,
				},
			})
			ctrl_future = CatController(
				storage=v2_storage,
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				clock=clock,
			)
			self.assertEqual(ctrl_future.economy.state.coins, 4321)
			self.assertIn("sky_attic", ctrl_future.economy.state.unlocked_zones)
			self.assertIn("future_neon_bed", ctrl_future.economy.state.owned_decors)
			ctrl_future.shutdown()

			reloaded_raw = v2_storage.load()
			self.assertIsNotNone(reloaded_raw)
			self.assertEqual(reloaded_raw["schema_version"], 3)  # type: ignore[index]
			self.assertEqual(reloaded_raw["future_top_feature"], {"enabled": True, "tier": 9})  # type: ignore[index]
			self.assertEqual(reloaded_raw["state"]["future_cat_badge"], "star_explorer")  # type: ignore[index]
			self.assertEqual(reloaded_raw["world"]["future_world_weather"], "aurora")  # type: ignore[index]
			self.assertEqual(reloaded_raw["world"]["placed_decor"]["future_loft_slot"], "future_neon_bed")  # type: ignore[index]
			self.assertEqual(reloaded_raw["economy"]["coins"], 4321)  # type: ignore[index]
			self.assertEqual(reloaded_raw["economy"]["future_vip_points"], 88)  # type: ignore[index]
			self.assertIn("sky_attic", reloaded_raw["economy"]["unlocked_zones"])  # type: ignore[index]

	def test_v141_refactor_zone_acoustics_butt_pat_and_shop_shortcuts(self) -> None:
		"""驗證 v1.4.1 五大改進：熟睡拍屁股不報錯、擴建動態 3D 音場、分區巡邏、數字鍵跳分類與玩具整併無損繼承。"""
		from nvdaCat.audio_engine import RoomPosition
		from nvdaCat.shop_service import find_shop_category_index

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_700_300_000.0)
			audio = AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), rng=random.Random(141), clock=clock, enable_worker=False)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v141.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(141),
				clock=clock,
				hour_provider=lambda: 9,
				date_provider=lambda: "2026-12-18",
			)
			ctrl.adopt_cat("芝麻")
			spoken.clear()

			# 1. 熟睡時拍屁股不會拋 NameError，且正常叫醒貓咪
			ctrl.personality.enter_rest_mode("sleeping", 300.0, clock.now, spot="cardboard_box")
			pat_sleep = ctrl.pat_cat_butt()
			self.assertEqual(pat_sleep["outcome"], "butt_pat_sleep_wake")
			self.assertTrue(pat_sleep["woke_up"])
			self.assertEqual(ctrl.personality.get_activity_mode(clock.now), "awake")

			# 2. 擴建區域會動態放大 3D 房間殘響尺度（0.72 -> 1.35），且殘響 PCM 長度實際拉開
			self.assertAlmostEqual(ctrl.economy.get_room_acoustic_scale(), 0.72)
			pcm_small = audio.render_stereo_pcm("meow_happy", RoomPosition(1.5, 1.5), apply_jitter=False, acoustic_env="room_reverb")
			ctrl.economy.state.coins = 30000
			for zid in ("sunny_window", "cozy_living", "dining_nook", "sun_balcony"):
				self.assertTrue(ctrl.execute_shop_action(f"buy_zone:{zid}")["ok"])
			self.assertAlmostEqual(ctrl.economy.get_room_acoustic_scale(), 1.35)
			pcm_large = audio.render_stereo_pcm("meow_happy", RoomPosition(1.5, 1.5), apply_jitter=False, acoustic_env="room_reverb")
			self.assertGreater(len(pcm_large), len(pcm_small))

			# 3. 巡邏點與日照跟隨已擴建區域：僅 1 區時不到 window_sill，解鎖陽台後會去陽台
			ctrl.economy.state.unlocked_zones = ["desk_corner"]
			ctrl.world.update_environment(9, "sunny", clock.now, unlocked_zones=["desk_corner"])
			self.assertNotEqual(ctrl.world.state.sunlight_spot, "window_sill")
			step_small = ctrl.world.decide_autonomous_step(
				"芝麻", "desk_right", 85, 80, 80, "sunny", 9, clock.now, unlocked_zones=["desk_corner"],
			)
			self.assertNotEqual(step_small["target_spot"], "window_sill")

			full_zones = ["desk_corner", "sunny_window", "cozy_living", "dining_nook", "sun_balcony"]
			ctrl.world.update_environment(9, "sunny", clock.now, unlocked_zones=full_zones)
			self.assertEqual(ctrl.world.state.sunlight_spot, "balcony")
			balcony_seen = False
			for i in range(25):
				st = ctrl.world.decide_autonomous_step(
					"芝麻", "desk_right", 85, 80, 80, "sunny", 9, clock.now + i, unlocked_zones=full_zones,
				)
				if st["target_spot"] == "balcony":
					balcony_seen = True
					break
			self.assertTrue(balcony_seen)

			# 4. 商店數字鍵 1～5 快速跳轉分類精準對應
			ctrl.economy.state.unlocked_zones = ["desk_corner"]
			shop_items = ctrl.get_shop_menu_items()
			expected_prefixes = {
				1: "buy_zone:",
				2: "buy_consumable:",
				3: "upgrade_facility:",
				4: "buy_decor:",
				5: "buy_accessory:",
			}
			for digit, prefix in expected_prefixes.items():
				hit = find_shop_category_index(shop_items, digit)
				self.assertIsNotNone(hit)
				idx, _cat_name = hit  # type: ignore[misc]
				self.assertTrue(shop_items[idx][0].startswith(prefix))

			# 5. 已整併移除重複的玩具箱選單，且舊存檔 owned_toys 自動無損轉為 owned_decors
			life_ids = [aid for aid, _lbl in ctrl.get_menu_actions("life")]
			self.assertNotIn("open_toy_box", life_ids)
			ctrl.shutdown()

			legacy_toys_path = os.path.join(tmpdir, "legacy_toys.json")
			legacy_storage = CatStorage(legacy_toys_path)
			legacy_storage.save({
				"version": 2,
				"schema_version": 2,
				"profile": {
					"name": "老玩家貓",
					"breed_id": "orange_tabby",
					"voice_id": "adult",
					"quirky_habit": "愛玩球",
					"initial_playful": 60,
					"initial_clingy": 50,
					"initial_tsundere": 40,
				},
				"state": {"mood": 80, "affinity": 50},
				"world": {"placed_decor": {"under_desk": "starter_box"}},
				"economy": {
					"coins": 500,
					"unlocked_zones": ["desk_corner"],
					"owned_decors": ["starter_box"],
					"owned_toys": ["bell_ball", "warm_blanket"],
				},
			})
			ctrl_toys = CatController(
				storage=legacy_storage,
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				clock=clock,
			)
			self.assertIn("bell_ball_track", ctrl_toys.economy.state.owned_decors)
			self.assertIn("plush_blanket_nest", ctrl_toys.economy.state.owned_decors)
			ctrl_toys.shutdown()

	def test_v142_anti_meow_spam_guards(self) -> None:
		"""驗證 v1.4.2 防連叫修復：終端機 UIA 雜訊過濾、跨房串門節流與被動叫聲全域冷卻。"""
		# 1. 終端機／微動畫／空白 UIA 通知應被過濾，不該觸發叫聲、消耗冷卻或灌高好奇心
		self.assertTrue(is_noisy_system_notification("TerminalTextOutput", "hello"))
		self.assertTrue(is_noisy_system_notification("Toast", "line", app_name="windowsterminal.exe"))
		self.assertTrue(is_noisy_system_notification("", "⠋", app_name="explorer", window_class="TermControl"))
		self.assertTrue(is_noisy_system_notification("", "   "))
		self.assertTrue(is_noisy_system_notification("system", "⠋⠙⠹"))
		self.assertFalse(is_noisy_system_notification("system", "新郵件"))
		self.assertFalse(is_noisy_system_notification("", "完成", app_name="explorer"))

		clock = FakeClock(1_700_200_000.0)
		with tempfile.TemporaryDirectory() as tmpdir:
			storage = CatStorage(os.path.join(tmpdir, "save.json"))
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				clock=clock,
				enable_worker=False,
			)
			ctrl = CatController(storage=storage, audio=audio, clock=clock)
			ctrl.adopt_cat("防吵小橘")
			audio._drain_queue()

			# 確認大量 TerminalTextOutput 不增加 curiosity，也不佔用真實系統通知 45 秒冷卻
			curiosity_before = ctrl.brain.curiosity
			for _ in range(10):
				clock.advance(1.0)
				res_noisy = ctrl.handle_system_notification(
					"TerminalTextOutput",
					"Generating...",
					app_name="windowsterminal",
					window_class="TermControl",
				)
				self.assertIsNone(res_noisy)
			self.assertLessEqual(ctrl.brain.curiosity, curiosity_before)
			self.assertEqual(audio._queue.qsize(), 0)

			# 在異房靜音隔離下收到真實通知，不應發聲也不應灌高 curiosity
			ctrl.handle_foreground_change("windowsterminal.exe", "PowerShell")
			audio._drain_queue()
			curiosity_away = ctrl.brain.curiosity
			notif_away = ctrl.handle_system_notification("Toast", "下載完成", app_name="explorer")
			self.assertIsNotNone(notif_away)
			self.assertLessEqual(ctrl.brain.curiosity, curiosity_away)
			self.assertEqual(audio._queue.qsize(), 0)

			# 切回桌面主房間且過了 45 秒通知冷卻與 25 秒被動叫聲冷卻後，真實通知可正常反應
			clock.advance(50.0)
			ctrl.handle_foreground_change("explorer.exe", "Program Manager", "Progman")
			audio._drain_queue()
			clock.advance(30.0)
			notif_home = ctrl.handle_system_notification("Toast", "收到新訊息", app_name="explorer")
			self.assertIsNotNone(notif_home)
			self.assertEqual(audio._queue.qsize(), 1)
			audio._drain_queue()

			# 2. 跨房串門節流：即使 clingy=99，切到次要視窗 10 秒內（20 次背景 tick）不會秒推門連叫
			ctrl.personality.state.clingy = 99
			ctrl.personality.state.energy = 90
			ctrl.world.state.visit_cooldown_until_ts = 0.0
			ctrl.handle_foreground_change("LINE.exe", "LINE")
			audio._drain_queue()
			entered_during_grace = False
			for _ in range(20):
				clock.advance(0.5)
				ev = ctrl.tick_background(clock.now)
				if ev and ev.get("event") == "cat_entered_room":
					entered_during_grace = True
			self.assertFalse(entered_during_grace)

			# 推進超過串門檢查間隔後，evaluate_room_visit 仍可正常運作
			ctrl._next_visit_check_ts = clock.now - 1.0
			self.assertGreater(ctrl._next_visit_check_ts, 0.0)
			ctrl.world.state.visit_cooldown_until_ts = 0.0
			clock.advance(300.0)
			entered_after = False
			for _ in range(15):
				ctrl._next_visit_check_ts = clock.now - 1.0
				ev = ctrl.tick_background(clock.now)
				if ev and ev.get("event") == "cat_entered_room":
					entered_after = True
					break
				clock.advance(1.0)
			self.assertTrue(entered_after)
			audio._drain_queue()

			# 3. 全域被動叫聲 25 秒冷卻：背景連發多個被動叫聲只允許第 1 聲，非叫聲與主動互動不受阻
			clock.advance(60.0)
			ctrl.handle_foreground_change("explorer.exe", "Program Manager", "Progman")
			audio._drain_queue()
			clock.advance(30.0)
			first_ok = audio.play("meow_curious", passive=True, source="test_bg_1")
			second_suppressed = audio.play("trill_greet", passive=True, source="test_bg_2")
			third_suppressed = audio.play(PASSIVE_VOCAL_CUES[0], passive=True, source="test_bg_3")
			non_vocal_ok = audio.play("paw_steps", passive=True, source="test_steps")
			self.assertTrue(first_ok)
			self.assertFalse(second_suppressed)
			self.assertFalse(third_suppressed)
			self.assertTrue(non_vocal_ok)
			self.assertEqual(audio._queue.qsize(), 2)

			# 主動互動（如跟牠聊天或呼叫牠）絕不被冷卻擋住
			chat_res = ctrl.chat_with_cat()
			self.assertIn("cue", chat_res)
			self.assertGreaterEqual(audio._queue.qsize(), 1)
			audio._drain_queue()

			# 推進超過預設被動冷卻秒數（30 秒）後，被動叫聲恢復可播放
			clock.advance(31.0)
			self.assertTrue(audio.play("meow_lazy", passive=True, source="test_bg_after"))

			# 4. GlobalPlugin.event_UIA_notification 在終端機雜訊時不應塞入佇列
			import importlib
			import nvdaCat
			class _DummyHook:
				def __init__(self):
					self.handlers = []
				def register(self, h):
					self.handlers.append(h)
				def unregister(self, h):
					if h in self.handlers:
						self.handlers.remove(h)
			class _DummyBase:
				def terminate(self):
					pass
			fake_modules = {
				"NVDAState": types.SimpleNamespace(WritePaths=types.SimpleNamespace(configDir=tmpdir)),
				"addonHandler": types.SimpleNamespace(initTranslation=lambda: None),
				"controlTypes": types.SimpleNamespace(State=types.SimpleNamespace(PROTECTED="PROTECTED")),
				"globalPluginHandler": types.SimpleNamespace(GlobalPlugin=_DummyBase),
				"gui": types.SimpleNamespace(mainFrame=None),
				"inputCore": types.SimpleNamespace(decide_handleRawKey=_DummyHook()),
				"logHandler": types.SimpleNamespace(log=types.SimpleNamespace(debugWarning=lambda m: None)),
				"scriptHandler": types.SimpleNamespace(script=lambda **kw: (lambda fn: fn)),
				"speech": types.SimpleNamespace(),
				"speech.extensions": types.SimpleNamespace(pre_speech=_DummyHook()),
				"speech.priorities": types.SimpleNamespace(SpeechPriority=types.SimpleNamespace(NOW=2, NORMAL=0)),
				"ui": types.SimpleNamespace(message=lambda *a, **kw: None),
				"wx": types.SimpleNamespace(CallAfter=lambda *a, **kw: None, ID_ANY=-1, EVT_MENU="EVT_MENU", Dialog=object),
			}
			import nvdaCat.ui_panel as ui_panel
			saved = {k: sys.modules.get(k) for k in fake_modules}
			try:
				sys.modules.update(fake_modules)
				importlib.reload(ui_panel)
				reloaded = importlib.reload(nvdaCat)
				plugin = reloaded.GlobalPlugin()
				term_obj = types.SimpleNamespace(
					appModule=types.SimpleNamespace(appName="windowsterminal"),
					windowClassName="TermControl",
				)
				toast_obj = types.SimpleNamespace(
					appModule=types.SimpleNamespace(appName="explorer"),
					windowClassName="Shell_TrayWnd",
				)
				uia_flags = []
				plugin.event_UIA_notification(
					term_obj,
					lambda: uia_flags.append("term"),
					displayString="Generating...",
					activityId="TerminalTextOutput",
				)
				self.assertEqual(plugin._controller._event_queue.qsize(), 0)
				plugin.event_UIA_notification(
					toast_obj,
					lambda: uia_flags.append("toast"),
					displayString="檔案傳輸完成",
					activityId="Toast",
				)
				self.assertEqual(plugin._controller._event_queue.qsize(), 1)
				self.assertEqual(uia_flags, ["term", "toast"])
				plugin.terminate()
			finally:
				for key, old_val in saved.items():
					if old_val is None:
						sys.modules.pop(key, None)
					else:
						sys.modules[key] = old_val
				importlib.reload(nvdaCat)

			ctrl.shutdown()

	def test_v150_always_on_zero_distraction_suite(self) -> None:
		"""驗證 v1.5.0 第一階段常駐零干擾強化：會議自動靜音、三套場景、獨立輸出裝置與統一事件熔斷。"""
		# 1. 會議／通話／錄音偵測應涵蓋專用軟體與瀏覽器／通訊軟體通話標題
		self.assertTrue(is_meeting_or_call_context("Zoom.exe", "Zoom Meeting"))
		self.assertTrue(is_meeting_or_call_context("obs64.exe", "OBS 30.0"))
		self.assertTrue(is_meeting_or_call_context("chrome.exe", "Google Meet - 專案週會"))
		self.assertTrue(is_meeting_or_call_context("LINE.exe", "語音通話中"))
		self.assertTrue(is_meeting_or_call_context("ms-teams.exe", "Microsoft Teams 會議"))
		self.assertFalse(is_meeting_or_call_context("Code.exe", "interactions.py"))

		clock = FakeClock(1_700_300_000.0)
		with tempfile.TemporaryDirectory() as tmpdir:
			storage = CatStorage(os.path.join(tmpdir, "save.json"))
			sink = RecordingSink()
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=sink,
				clock=clock,
				enable_worker=False,
			)
			spoken: list[str] = []
			ctrl = CatController(
				storage=storage,
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				clock=clock,
			)
			ctrl.adopt_cat("常駐小橘")
			audio._drain_queue()
			spoken.clear()

			# 驗證新手友善預設（日常陪伴場景、柔和音量與避讓、預設不開踩鍵盤搗蛋、24 小時新手放慢節奏）
			self.assertEqual(ctrl.profile.preferences.companion_preset, "daily_cozy")
			self.assertAlmostEqual(ctrl.profile.preferences.master_volume, 0.75, places=2)
			self.assertAlmostEqual(ctrl.profile.preferences.ducking_ratio, 0.22, places=2)
			self.assertFalse(ctrl.profile.preferences.keyboard_mischief_enabled)
			self.assertTrue(ctrl.profile.preferences.meeting_auto_mute)
			self.assertTrue(ctrl._is_newbie_grace_active(clock.now))

			# 2. 即使處於 8 秒切窗冷卻期間，切進會議／通話標題也要立刻開啟 meeting_quiet 並靜音全部背景事件
			ctrl.handle_foreground_change("chrome.exe", "技術文件")
			audio._drain_queue()
			clock.advance(2.0)  # 小於 8 秒切窗冷卻
			ctrl.handle_foreground_change("chrome.exe", "Google Meet - 客戶報告")
			self.assertTrue(ctrl.context.meeting_quiet)
			self.assertTrue(ctrl._is_meeting_muted())
			self.assertTrue(sink.stopped)

			# 在會議靜音期間：通知、Delete、背景送禮與生活計時器都必須完全安靜
			self.assertIsNone(ctrl.handle_system_notification("Toast", "新郵件", app_name="explorer"))
			self.assertIsNone(ctrl.handle_raw_key(VK_DELETE, True))
			ctrl._next_gift_ts = clock.now - 1.0
			ctrl._next_ambient_ts = clock.now - 1.0
			self.assertIsNone(ctrl.tick_background(clock.now))
			self.assertEqual(audio._queue.qsize(), 0)
			self.assertEqual(spoken, [])

			# 面板摘要應顯示自動靜音狀態，生活選單也提供場景與會議開關
			self.assertIn("會議／錄音自動靜音中", ctrl.get_panel_summary())
			life_ids = [aid for aid, _lbl in ctrl.get_menu_actions("life")]
			self.assertNotIn("cycle_companion_preset", life_ids)
			self.assertNotIn("toggle_meeting_mute", life_ids)

			# 若手動關閉會議自動靜音，即可恢復正常反應；再開回來再切回一般程式也恢復正常
			self.assertFalse(ctrl.toggle_meeting_auto_mute())
			self.assertFalse(ctrl._is_meeting_muted())
			self.assertTrue(ctrl.toggle_meeting_auto_mute())
			clock.advance(10.0)
			ctrl.handle_foreground_change("Code.exe", "main.py")
			self.assertFalse(ctrl.context.meeting_quiet)
			self.assertFalse(ctrl._is_meeting_muted())

			# 3. 三套常駐陪伴場景一鍵切換與持久化
			self.assertEqual(ctrl.apply_companion_preset("minimal_work", speak=False), "minimal_work")
			min_cfg = COMPANION_PRESET_CONFIGS["minimal_work"]
			self.assertEqual(ctrl.profile.preferences.presence_level, min_cfg["presence_level"])
			self.assertEqual(ctrl.profile.preferences.door_mode, "closed")
			self.assertFalse(ctrl.profile.preferences.midnight_zoomies_enabled)
			self.assertAlmostEqual(ctrl.profile.preferences.passive_vocal_cooldown_sec, 60.0, places=1)
			self.assertAlmostEqual(ctrl.audio._passive_vocal_cooldown_sec, 60.0, places=1)

			self.assertEqual(ctrl.cycle_companion_preset(), "daily_cozy")
			self.assertEqual(ctrl.cycle_companion_preset(), "clingy_play")
			self.assertEqual(ctrl.profile.preferences.presence_level, "high")
			self.assertTrue(ctrl.profile.preferences.keyboard_mischief_enabled)
			self.assertFalse(ctrl.profile.preferences.room_isolation_enabled)

			# 4. 獨立音訊輸出裝置清單安全查詢與設定持久化（即使無實體裝置也不會崩潰）
			devices = get_available_output_devices()
			self.assertGreaterEqual(len(devices), 1)
			self.assertEqual(devices[0][0], "")
			ctrl.apply_settings(
				master_volume=0.65,
				ducking_ratio=0.20,
				presence_level="low",
				weather_mode="sunny",
				narration_enabled=False,
				keyboard_mischief_enabled=False,
				midnight_zoomies_enabled=False,
				owner_birthday="",
				custom_sounds_dir="",
				companion_preset="custom",
				meeting_auto_mute=True,
				output_device="{0.0.0.00000000}.{usb-headset-test}",
				passive_vocal_cooldown_sec=45.0,
			)
			self.assertEqual(ctrl.audio.get_output_device(), "{0.0.0.00000000}.{usb-headset-test}")
			self.assertAlmostEqual(ctrl.audio._passive_vocal_cooldown_sec, 45.0, places=1)

			# 重新從磁碟讀回存檔，確認所有 v1.5.0 新偏好完整保留
			reloaded = CatController(
				storage=storage,
				audio=AudioEngine(sounds_dir=tmpdir, playback_sink=RecordingSink(), clock=clock, enable_worker=False),
				clock=clock,
			)
			self.assertEqual(reloaded.profile.preferences.companion_preset, "custom")
			self.assertEqual(reloaded.profile.preferences.output_device, "{0.0.0.00000000}.{usb-headset-test}")
			self.assertAlmostEqual(reloaded.profile.preferences.passive_vocal_cooldown_sec, 45.0, places=1)
			self.assertTrue(reloaded.profile.preferences.meeting_auto_mute)
			reloaded.shutdown()

			# 5. 統一外部事件速率熔斷器：暴衝只記 1 次警告並攔截超額事件，冷卻結束後自動恢復
			tripped_events: list[tuple[str, float]] = []
			breaker = EventRateBreaker(
				clock=clock,
				policies={"notify": (3, 5.0, 20.0)},
				on_trip=lambda ch, cd: tripped_events.append((ch, cd)),
			)
			self.assertTrue(breaker.allow("notify"))
			self.assertTrue(breaker.allow("notify"))
			self.assertTrue(breaker.allow("notify"))
			self.assertFalse(breaker.allow("notify"))  # 第 4 筆超過 3 筆上限，觸發熔斷
			self.assertFalse(breaker.allow("notify"))  # 冷卻中繼續攔截但不再重複呼叫 on_trip
			self.assertEqual(tripped_events, [("notify", 20.0)])
			snap = breaker.get_health_snapshot()
			self.assertTrue(snap["notify"]["open"])
			self.assertEqual(snap["notify"]["trips"], 1)
			self.assertEqual(snap["notify"]["dropped"], 2)
			clock.advance(21.0)
			self.assertFalse(breaker.is_open("notify"))
			self.assertTrue(breaker.allow("notify"))

			# 確認 CatController.enqueue_system_notification 也會在暴衝時熔斷保護佇列
			while not ctrl._event_queue.empty():
				ctrl._event_queue.get_nowait()
			for idx in range(30):
				ctrl.enqueue_system_notification("Toast", f"訊息 {idx}", app_name="explorer")
			self.assertLessEqual(ctrl._event_queue.qsize(), 8)
			self.assertTrue(ctrl.rate_breaker.is_open("notify"))

			ctrl.shutdown()

	def test_v160_dedicated_event_logger_full_coverage(self) -> None:
		"""驗證 v1.6.0 電子貓專屬完整事件紀錄檔：零遺漏、雜訊聚合、自動輪替與面板查紀錄。"""
		clock = FakeClock(1_700_400_000.0)
		with tempfile.TemporaryDirectory() as tmpdir:
			save_path = os.path.join(tmpdir, "save.json")
			expected_log = os.path.join(tmpdir, "nvdaCat_events.log")
			self.assertEqual(resolve_default_log_path(save_path), expected_log)

			storage = CatStorage(save_path)
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				clock=clock,
				enable_worker=False,
			)
			spoken: list[str] = []
			ctrl = CatController(
				storage=storage,
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				clock=clock,
			)
			self.assertEqual(ctrl.event_logger.log_path, expected_log)

			# 1. 互動、旁白抑制、音效播放與被動冷卻抑制、切換視窗與會議靜音都必須留下紀錄
			ctrl.adopt_cat("記錄小橘")
			ctrl.apply_companion_preset("daily_cozy", speak=False)
			ctrl.profile.preferences.narration_enabled = False
			ctrl.call_cat()
			ctrl.pet_cat("chin")
			ctrl.feed_meal()

			# 連續觸發兩次被動叫聲，第二聲應記錄 play_suppressed
			clock.advance(40.0)
			ctrl.audio.play("meow_curious", passive=True, source="test_first")
			ctrl.audio.play("trill_greet", passive=True, source="test_second")

			# 終端機雜訊通知多次聚合，不應洗版但會在沖刷時留下一筆 count=5 紀錄
			for _ in range(5):
				ctrl.handle_system_notification(
					"TerminalTextOutput",
					"Generating...",
					app_name="windowsterminal",
					window_class="TermControl",
				)

			# 會議靜音、背景貓腦／世界事件、速率熔斷、密碼欄保護與一般按鍵隱私
			ctrl.handle_foreground_change("chrome.exe", "Google Meet - 週會")
			clock.advance(10.0)
			ctrl.handle_foreground_change("Code.exe", "app.py")
			ctrl.handle_focus_change(True)
			ctrl.handle_focus_change(False)
			for ch in "secret":
				ctrl.handle_raw_key(ord(ch.upper()), True)
			ctrl._next_brain_arc_ts = clock.now - 1.0
			ctrl.tick_background(clock.now)
			for idx in range(15):
				ctrl.enqueue_system_notification("Toast", f"訊息 {idx}", app_name="explorer")

			# 2. 面板查詢與開啟紀錄檔指令都存在且可報讀摘要
			life_ids = [aid for aid, _lbl in ctrl.get_menu_actions("life")]
			self.assertIn("read_event_log", life_ids)
			self.assertIn("read_event_log", life_ids)

			summary_text = ctrl.read_recent_event_log(6)
			self.assertIn("最近", summary_text)
			open_res = ctrl.open_event_log_file(launch=False)
			self.assertEqual(open_res["path"], expected_log)

			ctrl.shutdown()
			self.assertTrue(os.path.exists(expected_log))
			with open(expected_log, "r", encoding="utf-8") as fh:
				content = fh.read()

			for expected_token in (
				"[SYSTEM] startup",
				"[INTERACT] adopt_cat",
				"[INTERACT] call_cat",
				"[INTERACT] pet_cat",
				"[INTERACT] feed_meal",
				"[AUDIO] play",
				"[AUDIO] play_suppressed",
				"[SPEECH] speak_suppressed",
				"[CONTEXT] meeting_mute_active",
				"[CONTEXT] meeting_mute_ended",
				"[CONTEXT] focus_protected",
				"[NOTIFY] noisy_notify",
				"count=5",
				"[BREAKER] rate_breaker_trip",
				"[SYSTEM] shutdown",
			):
				self.assertIn(expected_token, content)
			# 確保原始打字內容不會外洩進紀錄檔
			self.assertNotIn("secret", content)

			# 3. 驗證檔案超過 max_bytes 時自動輪替成 .old.log 且新紀錄不遺失
			rot_path = os.path.join(tmpdir, "rotate_test.log")
			rot_logger = CatEventLogger(log_path=rot_path, max_bytes=4096, clock=clock, async_write=False)
			for i in range(80):
				rot_logger.log("WORLD", f"step_{i}", "測試自動輪替紀錄行內容長度足夠觸發門檻", idx=i)
			rot_logger.close()
			old_rot = os.path.join(tmpdir, "rotate_test.old.log")
			self.assertTrue(os.path.exists(old_rot))
			self.assertTrue(os.path.exists(rot_path))
			with open(rot_path, "r", encoding="utf-8") as fh:
				new_content = fh.read()
			self.assertIn("step_79", new_content)

	def test_v170_integrated_care_pet_dialog_and_new_features(self) -> None:
		"""驗證 v1.7.0：一鍵整理房間、身體打理、健康檢查、摸貓貓合併與連段、自動設施、踩奶與鄰居貓串門子。"""
		from unittest import mock

		from nvdaCat import care_service
		from nvdaCat.personality_engine import PersonalityState

		with tempfile.TemporaryDirectory() as tmpdir:
			spoken: list[str] = []
			clock = FakeClock(1_800_000_000.0)
			audio = AudioEngine(
				sounds_dir=tmpdir,
				playback_sink=RecordingSink(),
				rng=random.Random(170),
				clock=clock,
				enable_worker=False,
			)
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmpdir, "v170.json")),
				audio=audio,
				speak_callback=lambda text, urgent=False: spoken.append(text),
				rng=random.Random(170),
				clock=clock,
				hour_provider=lambda: 15,
				date_provider=lambda: "2026-12-19",
			)
			ctrl.adopt_cat("圓圓")
			state = ctrl.personality.state
			state.activity_mode = "awake"
			state.mode_until_ts = clock.now + 3600.0

			# 1. 整理房間一鍵全包：貓砂、水碗、飯碗、貓抓板、倒地杯子
			state.litter_cleanliness = 40
			ctrl.world.state.water_bowl_level = 10
			ctrl.world.state.food_bowl_level = 20
			ctrl.world.state.scratcher_wear = 90
			ctrl.world.state.desk_cup_knocked = True
			label = dict(ctrl.get_menu_actions("daily"))["tidy_room"]
			for keyword in ("扶起", "清貓砂", "補水", "乾乾", "貓抓板"):
				self.assertIn(keyword, label)
			self.assertEqual(ctrl.get_menu_actions("daily")[0][0], "tidy_room")
			tidy = ctrl.execute_menu_action("tidy_room")
			self.assertEqual(tidy["outcome"], "tidied")
			self.assertEqual(len(tidy["cleaned"]), 5)  # type: ignore[arg-type]
			self.assertEqual(state.litter_cleanliness, 100)
			self.assertEqual(ctrl.world.state.water_bowl_level, 100)
			self.assertEqual(ctrl.world.state.food_bowl_level, 100)
			self.assertEqual(ctrl.world.state.scratcher_wear, 0)
			self.assertFalse(ctrl.world.state.desk_cup_knocked)
			self.assertEqual(ctrl.tidy_room()["outcome"], "all_tidy")

			# 2. 選單合併：舊的單項清砂與六種摸貓已經收進單一入口
			daily_ids = [aid for aid, _lbl in ctrl.get_menu_actions("daily")]
			for merged_id in ("care_routine", "pet_head", "pet_chin", "pet_back", "pet_belly", "pat_butt", "nose_boop"):
				self.assertNotIn(merged_id, daily_ids)
			for new_id in ("open_pet_dialog", "groom_body", "health_check", "care_checklist"):
				self.assertIn(new_id, daily_ids)
			self.assertTrue(ctrl.execute_menu_action("open_pet_dialog")["needs_pet_dialog"])
			self.assertEqual(len(ctrl.get_pet_menu_items()), 6)

			# 3. 身體打理：洗澡時自動包含梳毛，只做該做的項目
			state.groom_level = 20
			state.nail_level = 10.0
			state.teeth_level = 10.0
			state.bath_level = 5.0
			body_label = dict(ctrl.get_menu_actions("daily"))["groom_body"]
			for keyword in ("梳毛", "剪指甲", "刷牙", "洗澡"):
				self.assertIn(keyword, body_label)
			body = ctrl.execute_menu_action("groom_body")
			self.assertEqual(body["outcome"], "body_care_done")
			self.assertEqual(set(body["done"]), {"nails", "teeth", "bath"})  # type: ignore[arg-type]
			self.assertEqual(state.groom_level, 100)
			self.assertEqual(state.nail_level, 100.0)
			self.assertEqual(state.bath_level, 100.0)
			self.assertTrue(any(m["id"] == "first_bath" for m in state.memories))

			# 4. 經過時間毛髮、指甲、牙齒會自然變髒（小數不再被四捨五入吃掉）
			state.last_decay_ts = clock.now
			clock.advance(7200.0)
			ctrl.personality.update_time_decay(clock.now)
			self.assertLess(state.groom_level, 100)
			self.assertLess(state.nail_level, 100.0)
			self.assertLess(state.teeth_level, 100.0)

			# 5. 健康檢查與每日照顧清單
			state.weight_g = 5600.0
			check_up = ctrl.execute_menu_action("health_check")
			self.assertEqual(check_up["weight_status"], "chubby")
			self.assertIn("coins_gained", check_up)
			self.assertNotIn("coins_gained", ctrl.health_check())
			state.weight_g = 3400.0
			self.assertEqual(ctrl.health_check()["weight_status"], "lean")
			checklist = ctrl.execute_menu_action("care_checklist")
			self.assertIn("今日已完成", str(checklist["narration"]))

			# 6. 摸貓貓連段：下巴→背上→頭頂達成完美順毛，中途插入其他撫摸就中斷
			state.activity_mode = "awake"
			state.pet_patience_limit = 5
			state.pet_count = 0
			ctrl.brain.wariness = 0.0
			before_strokes = state.perfect_strokes
			last_stroke: dict = {}
			for stroke_id in ("pet_chin", "pet_back", "pet_head"):
				last_stroke = ctrl.execute_pet_action(stroke_id)
			self.assertTrue(last_stroke.get("perfect_stroke"))
			self.assertEqual(state.perfect_strokes, before_strokes + 1)
			self.assertTrue(any(m["id"] == "perfect_stroke" for m in state.memories))
			ctrl._stroke_chain.clear()
			ctrl.execute_pet_action("pet_chin")
			ctrl.execute_pet_action("nose_boop")
			ctrl.execute_pet_action("pet_back")
			broken = ctrl.execute_pet_action("pet_head")
			self.assertFalse(broken.get("perfect_stroke", False))

			# 7. 自動設施：最高階設備會自己補水、添乾乾、清砂，沒升級則不動
			ctrl.world.state.food_bowl_level = 10
			ctrl.world.state.water_bowl_level = 10
			state.litter_cleanliness = 30
			ctrl.economy.state.facility_levels = {"bowl": 0, "water": 0, "litter": 0}
			self.assertEqual(care_service.run_auto_facilities(ctrl, clock.now), [])
			ctrl.economy.state.facility_levels = {"bowl": 2, "water": 2, "litter": 2}
			self.assertEqual(
				set(care_service.run_auto_facilities(ctrl, clock.now)),
				{"auto_feeder", "auto_water", "auto_litter"},
			)
			self.assertEqual(ctrl.world.state.food_bowl_level, 100)
			self.assertEqual(ctrl.world.state.water_bowl_level, 100)
			self.assertGreaterEqual(state.litter_cleanliness, 90)

			# 8. 貓咪主動踩奶討摸：置頂回應項、回應後加親密度，過期則提示錯過
			state.affinity = 80
			state.last_knead_ts = 0.0
			ctrl._next_knead_check_ts = 0.0
			with mock.patch.object(ctrl.rng, "random", return_value=0.0):
				knead_event = care_service.maybe_start_knead(ctrl, clock.now)
			self.assertIsNotNone(knead_event)
			self.assertEqual(knead_event["event"], "cat_knead")  # type: ignore[index]
			self.assertEqual(ctrl.get_menu_actions("daily")[0][0], "respond_knead")
			affinity_before = state.affinity
			knead_reply = ctrl.execute_menu_action("respond_knead")
			self.assertEqual(knead_reply["outcome"], "knead_answered")
			self.assertGreater(state.affinity, affinity_before)
			self.assertEqual(ctrl.respond_knead()["outcome"], "knead_expired")

			# 9. 鄰居貓隔著窗戶串門子並記錄里程碑
			ctrl._next_neighbor_ts = 0.0
			neighbor_event = care_service.maybe_start_neighbor_visit(ctrl, clock.now)
			self.assertEqual(neighbor_event["event"], "neighbor_visit")  # type: ignore[index]
			self.assertEqual(state.neighbor_visits, 1)
			self.assertTrue(any(m["id"] == "first_neighbor_friend" for m in state.memories))

			# 10. 新欄位存檔往返不遺失
			reloaded = PersonalityState.from_dict(state.to_dict(), ctrl.profile)
			self.assertEqual(reloaded.nail_level, state.nail_level)
			self.assertEqual(reloaded.perfect_strokes, state.perfect_strokes)
			self.assertEqual(reloaded.neighbor_visits, 1)
			self.assertEqual(reloaded.last_health_check_date, "2026-12-19")
			ctrl.shutdown()


if __name__ == "__main__":
	unittest.main()
