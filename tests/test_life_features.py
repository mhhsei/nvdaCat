"""針對 22 項進階活體生活功能的完整單元測試。"""

from __future__ import annotations

import datetime
import os
import random
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
	sys.path.insert(0, ROOT)

from globalPlugins.nvdaCat import audio_engine, life_service, menu_builder
from globalPlugins.nvdaCat.interactions import CatController
from globalPlugins.nvdaCat.life_features import (
	LifeFeaturesState,
	classify_system_sound_event,
	detect_season_and_festival,
	evaluate_slow_blink,
	export_visiting_profile_json,
	parse_visiting_profile_json,
)
from globalPlugins.nvdaCat.storage import CatStorage


class _SilentAudio:
	"""測試用靜音假音效引擎，記錄所有播出的音效代號。"""

	def __init__(self) -> None:
		self.played: list[str] = []

	def set_event_logger(self, logger) -> None:
		pass

	def set_volume(self, v: float) -> None:
		pass

	def set_ducking_ratio(self, r: float) -> None:
		pass

	def set_room_scale(self, s: float) -> None:
		pass

	def set_custom_sounds_dir(self, d: str) -> None:
		pass

	def set_output_device(self, dev: str) -> None:
		pass

	def set_passive_vocal_cooldown(self, sec: float) -> None:
		pass

	def notify_speech_active(self, hold_seconds: float = 1.0) -> None:
		pass

	def play(self, cue: str, **kwargs) -> None:
		self.played.append(cue)

	def play_moving(self, cue: str, *args, **kwargs) -> None:
		self.played.append(cue)

	def play_ambient_bed(self, cue: str, *args, **kwargs) -> None:
		self.played.append(cue)

	def stop_ambient(self) -> None:
		pass

	def close(self) -> None:
		pass


class TestLifeFeatures(unittest.TestCase):
	"""驗證 22 項新功能的因果、存檔相容性、音效合成與選單整合。"""

	def _make_controller(self, tmpdir: str, date_str: str = "2026-12-20", hour: int = 10) -> tuple[CatController, _SilentAudio, list[str]]:
		save_path = os.path.join(tmpdir, "nvdaCat_save.json")
		audio = _SilentAudio()
		spoken: list[str] = []
		ctrl = CatController(
			storage=CatStorage(save_path),
			audio=audio,  # type: ignore[arg-type]
			speak_callback=lambda text, urgent=False: spoken.append(text),
			rng=random.Random(42),
			clock=lambda: 1700000000.0,
			hour_provider=lambda: hour,
			date_provider=lambda: date_str,
		)
		return ctrl, audio, spoken

	def test_litter_box_and_mat_accident_causality(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, audio, _ = self._make_controller(tmp)
			ctrl.personality.state.litter_cleanliness = 15
			res = life_service.use_litter_box(ctrl)
			self.assertTrue(res["on_mat"])
			self.assertTrue(ctrl.life.litter.mat_accident)
			cleaned = life_service.scoop_litter_and_clean(ctrl)
			self.assertTrue(cleaned["had_accident"])
			self.assertFalse(ctrl.life.litter.mat_accident)
			self.assertEqual(ctrl.personality.state.litter_cleanliness, 100)
			self.assertIn("litter_accident", audio.played)
			self.assertIn("litter_scoop", audio.played)

	def test_hairball_cough_step_and_clean(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp, date_str="2026-04-10")
			self.assertTrue(ctrl.life.hairball.needs_brushing(1700000000.0, datetime.date(2026, 4, 10)))
			ctrl.life.hairball.trigger_cough(1700000000.0)
			self.assertTrue(ctrl.life.hairball.carpet_hairball)
			stepped = ctrl.life.hairball.step_on_if_present()
			self.assertIsNotNone(stepped)
			self.assertEqual(ctrl.life.hairball.stepped_count, 1)
			cleaned = life_service.clean_hairball(ctrl)
			self.assertTrue(cleaned["had_hairball"])
			self.assertFalse(ctrl.life.hairball.carpet_hairball)

	def test_sound_album_record_and_replay(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, audio, _ = self._make_controller(tmp)
			added = life_service.record_album_moment(ctrl, "first_purr", "第一次呼嚕", "purr_soft", "暖暖呼嚕")
			self.assertTrue(added)
			self.assertFalse(life_service.record_album_moment(ctrl, "first_purr", "重複", "purr_soft", "重複"))
			res = life_service.replay_latest_album(ctrl)
			self.assertTrue(res["has_entry"])
			self.assertIn("purr_soft", audio.played)

	def test_face_step_alarm_escalation_and_dismiss(self) -> None:
		state = LifeFeaturesState()
		state.alarm.set_time(7, 30, True)
		dt = datetime.datetime(2026, 12, 20, 7, 30)
		ev0 = state.alarm.check_trigger(dt, 1000.0, "2026-12-20")
		self.assertIsNotNone(ev0)
		self.assertEqual(ev0["stage"], 0)  # type: ignore[index]
		# 響鈴後不到 10 秒不洗版，滿 10 秒就持續做下一個貓叫／動作
		self.assertIsNone(state.alarm.check_trigger(dt, 1005.0, "2026-12-20"))
		ev_repeat = state.alarm.check_trigger(dt, 1011.0, "2026-12-20")
		self.assertIsNotNone(ev_repeat)
		self.assertNotEqual(ev_repeat["cue"], ev0["cue"])  # type: ignore[index]
		# 過 60 秒升到第 1 階段（踩臉／拍頭），過 180 秒升到第 2 階段（狂喵）
		ev1 = state.alarm.check_trigger(dt, 1070.0, "2026-12-20")
		self.assertEqual(ev1["stage"], 1)  # type: ignore[index]
		ev2 = state.alarm.check_trigger(dt, 1190.0, "2026-12-20")
		self.assertEqual(ev2["stage"], 2)  # type: ignore[index]
		self.assertTrue(state.alarm.dismiss())
		self.assertFalse(state.alarm.ringing)
		self.assertIsNone(state.alarm.check_trigger(dt, 1210.0, "2026-12-20"))

	def test_season_and_festival_detection(self) -> None:
		self.assertEqual(detect_season_and_festival(datetime.date(2026, 12, 20)), ("winter", "christmas"))
		self.assertEqual(detect_season_and_festival(datetime.date(2026, 2, 1)), ("winter", "lunar_new_year"))
		state = LifeFeaturesState()
		ev = state.season.trigger_festival_event(datetime.date(2026, 12, 20), 20.0, 1000.0, random.Random(1))
		if ev:
			self.assertEqual(ev["event"], "christmas_tree_bell")

	def test_slow_blink_and_new_home_trust(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			ctrl.adopt_cat("奶泡")
			res = evaluate_slow_blink(95, "奶泡", random.Random(0))
			self.assertIn("reciprocated", res)
			# 驗證四種個性化剛到新家反應互不相同
			state = LifeFeaturesState()
			social_note = state.new_home.start_if_new(tsundere=0.2, playful=0.8, clingy=0.8)
			self.assertEqual(state.new_home.style, "social_explorer")
			self.assertTrue(state.new_home.graduated)
			shy_note = state.new_home.start_if_new(tsundere=0.2, playful=0.2, clingy=0.2)
			self.assertEqual(state.new_home.style, "shy_hider")
			self.assertTrue(state.new_home.active)
			spicy_note = state.new_home.start_if_new(tsundere=0.85, playful=0.3, clingy=0.2)
			self.assertEqual(state.new_home.style, "spicy_tsundere")
			curious_note = state.new_home.start_if_new(tsundere=0.3, playful=0.6, clingy=0.5)
			self.assertEqual(state.new_home.style, "cautious_curious")
			self.assertEqual(len({social_note, shy_note, spicy_note, curious_note}), 4)
			note = state.new_home.build_trust(100)
			self.assertIsNotNone(note)
			self.assertTrue(state.new_home.graduated)

	def test_second_cat_neighbor_and_guest_export_import(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			# 只有 1 個房間區域時，即使親密度滿 100 也絕對不可領養第 2 隻貓
			ctrl.personality.state.affinity = 100
			ctrl.life.new_home.active = False
			blocked = life_service.adopt_or_play_second_cat(ctrl, "布丁")
			self.assertFalse(blocked["adopted_now"])
			self.assertTrue(blocked.get("blocked_by_gate"))
			# 擴增第 2 個房間區域（sunny_window）後，才能領養第 2 隻完整貓咪
			ctrl.economy.state.unlocked_zones.append("sunny_window")
			adopted = life_service.adopt_or_play_second_cat(ctrl, "布丁")
			self.assertTrue(adopted["adopted_now"])
			self.assertEqual(ctrl.get_cat_count(), 2)
			prev_bond = ctrl.life.second_cat.bond
			play_res = life_service.adopt_or_play_second_cat(ctrl)
			self.assertGreater(ctrl.life.second_cat.bond, prev_bond)
			self.assertIn(play_res["event"], ("duo_observe", "duo_groom", "duo_jealous", "duo_chase"))
			nb = life_service.trigger_neighbor_cat(ctrl)
			self.assertEqual(nb["event"], "neighbor_standoff")

			raw = export_visiting_profile_json("芝麻", "賓士貓", "愛呼嚕")
			self.assertIsNotNone(parse_visiting_profile_json(raw))
			imp = life_service.import_guest_card_text(ctrl, raw)
			self.assertTrue(imp["ok"])
			self.assertTrue(ctrl.life.visiting.is_visiting(1700000000.0))

	def test_vet_carrier_dream_ghost_chair_and_delivery_box(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			ctrl.life.seat_stolen = True
			self.assertTrue(life_service.ask_cat_off_chair(ctrl)["was_stolen"])
			ctrl.life.delivery.active_box = True
			ctrl.life.delivery.box_name = "測試紙箱"
			ctrl.life.delivery.box_durability = 100
			self.assertTrue(life_service.play_delivery_box(ctrl)["has_box"])
			self.assertFalse(life_service.trigger_vet_carrier(ctrl)["found"])
			self.assertTrue(life_service.trigger_vet_carrier(ctrl)["found"])
			self.assertEqual(life_service.listen_cat_dream(ctrl)["event"], "dream_talk")
			self.assertEqual(life_service.trigger_ghost_corner(ctrl)["event"], "ghost_corner")

	def test_aging_stage_and_system_sound_classifier(self) -> None:
		state = LifeFeaturesState()
		self.assertEqual(state.get_life_stage(3), "kitten")
		self.assertEqual(state.get_life_stage(40), "adult")
		self.assertEqual(state.get_life_stage(220), "adult")
		state.aging_enabled = True
		self.assertEqual(state.get_life_stage(220), "senior")
		self.assertEqual(classify_system_sound_event("win", "系統發生錯誤", "explorer"), "error")
		self.assertEqual(classify_system_sound_event("chat", "收到新訊息", "line"), "notification")

	def test_new_audio_cues_synthesize_without_error(self) -> None:
		rng = random.Random(7)
		cues = (
			"litter_accident",
			"hairball_cough",
			"squish_step",
			"alarm_meow_soft",
			"alarm_face_step",
			"alarm_pat_head",
			"alarm_urgent_meow",
			"christmas_bell_roll",
			"firecracker_pop",
			"ghost_growl",
			"water_lap_cup",
			"ear_twitch",
			"startup_run_greet",
			"shutdown_sit_bye",
			"duo_meow_duet",
			"neighbor_standoff",
			"dream_mumble",
			"box_rustle",
			"step_soft",
		)
		for cue in cues:
			samples = audio_engine._synthesize_cue_mono(cue, 22050, rng)
			self.assertGreater(len(samples), 0, cue)

	def test_persistence_roundtrip_and_menu_dispatch(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			ctrl.adopt_cat("圓圓")
			ctrl.economy.state.unlocked_zones.append("sunny_window")
			ctrl.life.second_cat.adopt("湯圓", "2026-12-20")
			ctrl.life.alarm.set_time(6, 45, True)
			ctrl.save_state(fsync=False)

			ctrl2, _, _ = self._make_controller(tmp)
			self.assertEqual(ctrl2.life.second_cat.name, "湯圓")
			self.assertEqual(ctrl2.life.alarm.format_time(), "06:45")
			daily_ids = {aid for aid, _ in menu_builder.build_menu_actions(ctrl2, "daily")}
			life_ids = {aid for aid, _ in menu_builder.build_menu_actions(ctrl2, "life")}
			self.assertIn("slow_blink", daily_ids)
			self.assertIn("play_with_loot", daily_ids)
			self.assertNotIn("scoop_litter", daily_ids)
			self.assertNotIn("brush_hairball", daily_ids)
			self.assertNotIn("clean_hairball", daily_ids)
			self.assertIn("alarm_set", life_ids)
			self.assertIn("export_guest", life_ids)
			self.assertEqual(life_service.parse_alarm_time_text("07:30"), (7, 30))
			self.assertEqual(life_service.parse_alarm_time_text("8：15"), (8, 15))
			self.assertEqual(life_service.parse_alarm_time_text("0645"), (6, 45))
			self.assertIsNone(life_service.parse_alarm_time_text("25:99"))
			self.assertTrue(life_service.set_wake_alarm_from_text(ctrl2, "08:05")["ok"])
			self.assertEqual(ctrl2.life.alarm.format_time(), "08:05")
			res = menu_builder.dispatch_menu_action(ctrl2, "toggle_aging")
			self.assertTrue(res["aging_enabled"])

	def test_live_weather_variety_and_decor_based_room_description(self) -> None:
		from globalPlugins.nvdaCat.weather_service import (
			LiveWeatherService,
			TIME_PERIOD_DESCRIPTIONS,
			WEATHER_CONDITION_DESCRIPTIONS,
			describe_room_by_placed_decor,
		)
		from globalPlugins.nvdaCat.cat_profile import DECOR_CATALOG, ROOM_DECOR_SLOTS

		# 驗證每一種天氣與時間場景都至少有 5 種不同描述
		self.assertGreaterEqual(len(WEATHER_CONDITION_DESCRIPTIONS), 9)
		for cond, lines in WEATHER_CONDITION_DESCRIPTIONS.items():
			self.assertGreaterEqual(len(set(lines)), 5, cond)
		for period, lines in TIME_PERIOD_DESCRIPTIONS.items():
			self.assertGreaterEqual(len(set(lines)), 5, period)

		svc = LiveWeatherService(clock=lambda: 1700000000.0, rng=random.Random(3), allow_network=False)
		_c1, t1 = svc.describe_window_now(hour=9, fallback_weather_mode="rainy")
		_c2, t2 = svc.describe_window_now(hour=9, fallback_weather_mode="rainy")
		self.assertNotEqual(t1, t2)

		decor_text = describe_room_by_placed_decor(
			{"under_desk": "starter_box"},
			ROOM_DECOR_SLOTS,
			DECOR_CATALOG,
			rng=random.Random(1),
		)
		self.assertIn("破舊小紙箱", decor_text)
		empty_text = describe_room_by_placed_decor({}, ROOM_DECOR_SLOTS, DECOR_CATALOG, rng=random.Random(1))
		self.assertNotIn("破舊小紙箱", empty_text)

		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			res = ctrl.listen_room()
			self.assertIn("破舊小紙箱", str(res["narration"]))
			self.assertIn("window_condition", res)

	def test_wander_out_silence_and_real_map_loot(self) -> None:
		from globalPlugins.nvdaCat.wander_service import RealMapWanderService

		with tempfile.TemporaryDirectory() as tmp:
			ctrl, audio, _ = self._make_controller(tmp)
			out_res = life_service.send_cat_wandering(ctrl, duration_minutes=10)
			self.assertFalse(out_res["already_out"])
			self.assertTrue(ctrl.life.is_wandering_out(1700000000.0))
			# 鐵律：貓不在家時，任何優先級都不可聽見貓的聲音
			self.assertFalse(ctrl._is_cat_audible("normal"))
			self.assertFalse(ctrl._is_cat_audible("critical"))

			audio.played.clear()
			call_res = ctrl.call_cat()
			self.assertEqual(call_res["outcome"], "away_wandering")
			self.assertEqual(audio.played, [])

			room_res = ctrl.listen_room()
			self.assertNotIn("purr_soft", audio.played)
			self.assertIn("遊蕩", str(room_res["narration"]))

			# 回歸測試：貓不在家時，切回桌面主房間或觸發歡迎回家，都不會有任何貓聲
			audio.played.clear()
			ctrl.world.state.user_room_id = "room_terminal"
			ctrl.handle_foreground_change("explorer", "Program Manager", "Progman")
			self.assertNotIn("trill_greet", audio.played)
			self.assertNotIn("purr_soft", audio.played)
			self.assertIsNone(ctrl.check_welcome_home(away_seconds=1800.0))
			self.assertEqual(audio.played, [])

			# 時間未到不會觸發回家或任何室內貓聲音
			self.assertIsNone(life_service.tick_life_features(ctrl, 1700000100.0))
			# 時間到了才回家並播放門口迎接音效
			ret = life_service.tick_life_features(ctrl, 1700000700.0)
			self.assertIsNotNone(ret)
			self.assertEqual(ret["event"], "wander_returned")  # type: ignore[index]
			self.assertFalse(ctrl.life.is_wandering_out(1700000700.0))
			self.assertIn("startup_run_greet", audio.played)

			# 驗證追蹤路徑可以回顧剛走過的路徑，且一天最多只遊蕩 3 次
			track_res = life_service.track_wandering_cat(ctrl)
			self.assertTrue(track_res["has_timeline"])
			self.assertGreaterEqual(track_res["steps_visited"], 3)
			life_service.send_cat_wandering(ctrl, duration_minutes=5)
			ctrl.life.wander_until_ts = 0.0
			life_service.send_cat_wandering(ctrl, duration_minutes=5)
			ctrl.life.wander_until_ts = 0.0
			limit_res = life_service.send_cat_wandering(ctrl, duration_minutes=5)
			self.assertTrue(limit_res.get("daily_limit_reached"))

			# 驗證手動觸發的事件型項目已從日常選單移除，改成追蹤路徑
			daily_ids = {aid for aid, _ in menu_builder.build_menu_actions(ctrl, "daily")}
			self.assertIn("track_wandering", daily_ids)
			self.assertNotIn("send_wandering", daily_ids)
			self.assertNotIn("ghost_corner", daily_ids)
			self.assertNotIn("listen_dream", daily_ids)
			self.assertNotIn("neighbor_cat", daily_ids)
			self.assertNotIn("use_litter_box", daily_ids)

		# 驗證空手而歸與多樣化戰利品都會出現，且真實路名會寫進追蹤路徑
		svc = RealMapWanderService(allow_network=False)
		self.assertIsNone(svc.roll_loot("bakery", random.Random(1), empty_chance=1.0))
		self.assertIsNotNone(svc.roll_loot("convenience", random.Random(1), empty_chance=0.0))
		timeline = life_service._build_wander_timeline(
			"轉角咖啡廳",
			"cafe",
			1000.0,
			1600.0,
			random.Random(2),
			dest_street="和平東路",
			pass_street="復興南路",
		)
		self.assertIn("復興南路", str(timeline[1]["place"]))
		self.assertIn("和平東路", str(timeline[2]["place"]))
		self.assertIn("轉角咖啡廳", str(timeline[2]["place"]))

		# 驗證排程間隔：生病／吐毛球（hairball）頻率最低
		ranges = life_service.EVENT_INTERVAL_RANGES_SEC
		hairball_min = ranges["hairball"][0]
		for key, (low, _high) in ranges.items():
			if key != "hairball":
				self.assertGreaterEqual(hairball_min, low, key)

	def test_v180_unified_world_closed_loops_and_growth_milestones(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, audio, _ = self._make_controller(tmp)
			# 1. 整理房間單一真相：同時清掉貓砂、腳踏墊尿尿與地毯毛球
			ctrl.life.litter.mat_accident = True
			ctrl.life.litter.uses_since_scoop = 4
			ctrl.life.hairball.carpet_hairball = True
			ctrl.tidy_room()
			self.assertFalse(ctrl.life.litter.mat_accident)
			self.assertEqual(ctrl.life.litter.uses_since_scoop, 0)
			self.assertFalse(ctrl.life.hairball.carpet_hairball)

			# 2. 打理身體同步防毛球
			ctrl.life.hairball.last_brush_ts = 0.0
			ctrl.groom_body()
			self.assertGreater(ctrl.life.hairball.last_brush_ts, 0.0)

			# 3. 搶椅子可以用搖零食袋拐下來
			ctrl.life.seat_stolen = True
			ctrl.personality.state.satiety = 30
			ctrl.shake_treat_bag()
			self.assertFalse(ctrl.life.seat_stolen)

			# 4. 完整看獸醫閉環：躲貓貓 -> 健檢打針 -> 30 天保護
			r1 = life_service.trigger_vet_carrier(ctrl)
			self.assertFalse(r1["vet_done"])
			r2 = life_service.trigger_vet_carrier(ctrl)
			self.assertTrue(r2["vet_done"])
			self.assertGreater(ctrl.life.vet_protected_until_ts, 1700000000.0)

			# 5. 街區戰利品圖鑑與給貓玩
			ctrl.life.loot_codex.append("咖啡廳：瓦楞杯套")
			ctrl.life.loot_inventory.append("咖啡廳：瓦楞杯套")
			used = life_service.play_with_loot(ctrl)
			self.assertTrue(used["used"])
			self.assertEqual(len(ctrl.life.loot_inventory), 0)

			# 6. 初到新家磨合門檻：害羞型信任不足時不可硬摸或劇烈遊戲
			ctrl.life.new_home.start_if_new(tsundere=0.2, playful=0.2, clingy=0.2)
			gated_pet = menu_builder.dispatch_menu_action(ctrl, "open_pet_dialog")
			self.assertEqual(gated_pet.get("outcome"), "blocked_by_new_home")
			gated_wand = menu_builder.dispatch_menu_action(ctrl, "open_wand_game")
			self.assertEqual(gated_wand.get("outcome"), "blocked_by_new_home")

			# 7. 滿 14 天自動觸發成年高跳里程碑並寫入聲音相簿
			ctrl.personality.state.companionship_days = 14
			ctrl.life.adult_jump_milestone_done = False
			ev = life_service.tick_life_features(ctrl, 1700000000.0)
			self.assertIsNotNone(ev)
			self.assertEqual(ev["event"], "adult_jump_milestone")  # type: ignore[index]
			self.assertTrue(ctrl.life.adult_jump_milestone_done)
			self.assertTrue(any(e.entry_id == "adult_first_high_jump" for e in ctrl.life.album.entries))

			# 8. 外出遊蕩時 tick_background 不會再跑任何室內貓腦或房間事件
			ctrl.life.new_home.active = False
			ctrl.life.new_home.graduated = True
			life_service.send_cat_wandering(ctrl, duration_minutes=15)
			audio.played.clear()
			self.assertIsNone(ctrl.tick_background(1700000100.0))
			self.assertEqual(audio.played, [])

	def test_v181_wander_shutdown_silence_and_single_startup_greeting(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, audio, _ = self._make_controller(tmp)
			life_service.send_cat_wandering(ctrl, duration_minutes=10)
			audio.played.clear()
			farewell = life_service.play_shutdown_farewell_audio(ctrl)
			self.assertTrue(farewell.get("away_wandering"))
			self.assertEqual(audio.played, [])

			# 模擬關機超過 15 分鐘且剛好過了遊蕩回家時間，重開只播一次遊蕩回家迎接
			ctrl.life.wander_until_ts = 1699999000.0
			ctrl.life.wander_destination = "轉角咖啡廳"
			ctrl._startup_away_seconds = 3600.0
			audio.played.clear()
			res = life_service.handle_returning_startup(ctrl)
			self.assertIsNotNone(res)
			self.assertEqual(res["event"], "wander_returned")  # type: ignore[index]
			self.assertEqual(ctrl._startup_away_seconds, 0.0)
			self.assertIn("startup_run_greet", audio.played)
			self.assertNotIn("welcome_home", audio.played)

	def test_v182_no_sleep_wake_oscillation_during_afternoon_food_coma(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			clock_box = [1700000000.0]
			audio = _SilentAudio()
			ctrl = CatController(
				storage=CatStorage(os.path.join(tmp, "nvdaCat_save.json")),
				audio=audio,  # type: ignore[arg-type]
				speak_callback=lambda text, urgent=False: None,
				rng=random.Random(42),
				clock=lambda: clock_box[0],
				hour_provider=lambda: 12,
				date_provider=lambda: "2026-12-20",
			)
			ctrl.life.new_home.active = False
			ctrl.life.new_home.graduated = True
			ctrl.personality.state.satiety = 98
			ctrl.personality.state.energy = 86
			ctrl.personality.state.emotional_state = "food_coma"
			ctrl.personality.state.emotional_until_ts = clock_box[0] + 300.0
			ctrl.personality.state.last_decay_ts = clock_box[0] - 200.0
			ctrl.personality.state.activity_mode = "awake"
			ctrl.personality.state.mode_until_ts = clock_box[0] + 600.0

			transitions = []
			for _ in range(30):
				clock_box[0] += 0.6
				ev = ctrl.tick_background(clock_box[0])
				if ev and ev.get("event") in ("entered_sleep", "woke_up"):
					transitions.append(ev["event"])

			self.assertLessEqual(len(transitions), 1)
			self.assertLessEqual(abs(ctrl.personality.state.energy - 86), 2)

	def test_v183_update_service_version_compare_and_payload_parsing(self) -> None:
		import zipfile
		from globalPlugins.nvdaCat.update_service import (
			is_newer_version,
			parse_release_payload,
			parse_version,
			verify_addon_zip,
		)

		self.assertEqual(parse_version("v1.8.3"), (1, 8, 3))
		self.assertTrue(is_newer_version("v1.9.0", "1.8.3"))
		self.assertFalse(is_newer_version("1.8.3", "1.8.3"))
		self.assertFalse(is_newer_version("1.8.2", "1.8.3"))

		good_payload = {
			"tag_name": "v1.9.0",
			"body": "新功能",
			"assets": [
				{
					"name": "nvdaCat-1.9.0.nvda-addon",
					"browser_download_url": "https://github.com/mhhsei/nvdaCat/releases/download/v1.9.0/nvdaCat-1.9.0.nvda-addon",
				}
			],
		}
		info = parse_release_payload(good_payload, "1.8.3")
		self.assertIsNotNone(info)
		self.assertEqual(info.version, "1.9.0")  # type: ignore[union-attr]

		bad_payload = {
			"tag_name": "v2.0.0",
			"assets": [
				{
					"name": "nvdaCat-2.0.0.nvda-addon",
					"browser_download_url": "https://evil.example.com/nvdaCat-2.0.0.nvda-addon",
				}
			],
		}
		self.assertIsNone(parse_release_payload(bad_payload, "1.8.3"))

		with tempfile.TemporaryDirectory() as tmp:
			good_zip = os.path.join(tmp, "good.nvda-addon")
			with zipfile.ZipFile(good_zip, "w") as zf:
				zf.writestr("manifest.ini", 'name = "nvdaCat"\nversion = "1.9.0"\n')
			self.assertTrue(verify_addon_zip(good_zip))

			bad_zip = os.path.join(tmp, "bad.nvda-addon")
			with open(bad_zip, "w", encoding="utf-8") as fh:
				fh.write("not a zip")
			self.assertFalse(verify_addon_zip(bad_zip))

			ctrl, _, _ = self._make_controller(tmp)
			life_ids = {aid for aid, _ in menu_builder.build_menu_actions(ctrl, "life")}
			self.assertIn("check_updates", life_ids)
			self.assertIn("toggle_auto_update", life_ids)
			res = menu_builder.dispatch_menu_action(ctrl, "toggle_auto_update")
			self.assertFalse(res["enabled"])
			ctrl.save_state(fsync=False)

			ctrl2, _, _ = self._make_controller(tmp)
			self.assertFalse(ctrl2.life.auto_update_enabled)

	def test_multi_cat_zone_gating_full_features_and_log_tagging(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			ctrl, _, _ = self._make_controller(tmp)
			ctrl.adopt_cat("大橘")
			ctrl.life.new_home.active = False
			ctrl.life.new_home.graduated = True
			self.assertEqual(ctrl.get_max_cat_slots(), 1)
			self.assertEqual(ctrl.get_cat_count(), 1)

			# 1 區舊存檔若殘留空殼 second_cat，讀檔必須清除，不可出現複數貓咪
			ctrl.life.second_cat.adopted = True
			ctrl.life.second_cat.name = "幻影貓"
			ctrl.save_state(fsync=False)
			ctrl_clean, _, _ = self._make_controller(tmp)
			self.assertFalse(ctrl_clean.life.second_cat.adopted)
			self.assertEqual(ctrl_clean.life.second_cat.name, "")
			self.assertEqual(ctrl_clean.get_cat_count(), 1)

			# 1 區時領養第 2 隻必須被嚴格擋下；日常選單也不會出現複數貓咪切換
			self.assertTrue(ctrl_clean.adopt_additional_cat("布丁").get("blocked_by_gate"))
			daily_1 = {aid for aid, _ in menu_builder.build_menu_actions(ctrl_clean, "daily")}
			self.assertNotIn("switch_cat", daily_1)
			self.assertNotIn("care_all_cats", daily_1)

			# 擴增到 2 區（sunny_window）後領養第 2 隻完整貓咪「布丁」
			ctrl_clean.economy.state.unlocked_zones.append("sunny_window")
			self.assertEqual(ctrl_clean.get_max_cat_slots(), 2)
			r2 = ctrl_clean.adopt_additional_cat("布丁")
			self.assertTrue(r2["adopted_now"])
			self.assertEqual(ctrl_clean.get_cat_count(), 2)
			self.assertEqual(ctrl_clean.profile.name, "布丁")

			# 單獨對「布丁」使用完整功能（獨立狀態、改名不影響大橘）
			ctrl_clean.personality.state.satiety = 25
			ctrl_clean.life.hairball.carpet_hairball = True
			ctrl_clean.feed_meal()
			self.assertGreater(ctrl_clean.personality.state.satiety, 60)

			# 切換回「大橘」，確認兩隻狀態完全獨立
			sw = ctrl_clean.switch_active_cat(0)
			self.assertTrue(sw["switched"])
			self.assertEqual(ctrl_clean.profile.name, "大橘")
			ctrl_clean.personality.state.satiety = 30
			ctrl_clean.personality.state.litter_cleanliness = 20

			# 選單同時提供「切換貓咪（分開處理）」與「一起打理全部 2 隻貓」
			daily_2 = {aid for aid, _ in menu_builder.build_menu_actions(ctrl_clean, "daily")}
			self.assertIn("switch_cat", daily_2)
			self.assertIn("care_all_cats", daily_2)

			# 驗證「一起打理全部貓咪」一次照顧兩隻
			all_res = ctrl_clean.care_all_cats()
			self.assertEqual(set(all_res["cared_names"]), {"大橘", "布丁"})  # type: ignore[arg-type]
			self.assertEqual(ctrl_clean.personality.state.satiety, 100)
			self.assertEqual(ctrl_clean.personality.state.litter_cleanliness, 100)
			ctrl_clean.switch_active_cat(1)
			self.assertFalse(ctrl_clean.life.hairball.carpet_hairball)

			# 2 區時領養第 3 隻會被擋下；擴增到 3 區後才成功
			self.assertTrue(ctrl_clean.adopt_additional_cat("可可").get("blocked_by_gate"))
			ctrl_clean.life.new_home.active = False
			ctrl_clean.life.new_home.graduated = True
			ctrl_clean.economy.state.unlocked_zones.append("cozy_living")
			r3 = ctrl_clean.adopt_additional_cat("可可")
			self.assertTrue(r3["adopted_now"])
			self.assertEqual(ctrl_clean.get_cat_count(), 3)

			# 驗證存檔重讀完整保留 3 隻獨立貓咪
			ctrl_clean.save_state(fsync=False)
			ctrl_reload, _, _ = self._make_controller(tmp)
			self.assertEqual(ctrl_reload.get_cat_count(), 3)
			self.assertEqual({s["profile"].name for s in ctrl_reload._cat_roster}, {"大橘", "布丁", "可可"})

			# 驗證事件紀錄檔清楚標記每隻貓的名字
			ctrl_clean.event_logger.flush()
			with open(ctrl_clean.event_logger.log_path, "r", encoding="utf-8") as fh:
				log_text = fh.read()
			self.assertIn("cat=大橘", log_text)
			self.assertIn("cat=布丁", log_text)
			self.assertIn("cat=可可", log_text)


if __name__ == "__main__":
	unittest.main()
