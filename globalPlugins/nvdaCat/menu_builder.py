"""無障礙互動面板摘要、三分頁選單建構與表驅動動作分派器。

把原本堆在總控制器裡的大量文字組裝與條件分派抽成精簡的表驅動模組，
讓日常逗貓、房間商店、生活與設定三個分頁更容易擴充與維護。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Dict, List, Tuple

from .cat_profile import (
	ACCESSORY_CATALOG,
	AMBIENT_NARRATION_LABELS,
	COMPANION_PRESET_LABELS,
	DOOR_MODE_LABELS,
	PRESENCE_LABELS,
	ROOM_SPOTS,
	WEATHER_LABELS,
)
from .context_watcher import ROOM_LABELS
from .economy import CONSUMABLE_CATALOG, ROOM_ZONE_ORDER
from . import care_service
from . import life_service
from . import shop_service

if TYPE_CHECKING:
	from .interactions import CatController

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 純彈出對話框的動作旗標對照表，避免重複撰寫大量單行分支
_DIALOG_PROMPT_FLAGS: Dict[str, str] = {
	"open_room_decor": "needs_decor_dialog",
	"whisper_cat": "needs_whisper_prompt",
	"open_cuddle": "needs_cuddle_dialog",
	"open_wand_game": "needs_wand_dialog",
	"open_fetch_game": "needs_fetch_dialog",
	"open_hide_seek": "needs_hide_seek_dialog",
	"open_tricks": "needs_tricks_dialog",
	"open_pet_dialog": "needs_pet_dialog",
	"rename_cat": "needs_rename_prompt",
	"alarm_set": "needs_alarm_prompt",
}

# 直接執行並將回傳字典展開進回應的互動方法對照表
_DICT_HANDLERS: Dict[str, Callable[["CatController"], Dict[str, object]]] = {
	"call": lambda c: c.call_cat(),
	"listen_room": lambda c: c.listen_room(),
	"tidy_room": lambda c: c.tidy_room(),
	"chat_cat": lambda c: c.chat_with_cat(),
	"nose_boop": lambda c: c.execute_pet_action("nose_boop"),
	"say_good_night": lambda c: c.say_good_night(),
	"pet_head": lambda c: c.execute_pet_action("pet_head"),
	"pet_chin": lambda c: c.execute_pet_action("pet_chin"),
	"pat_butt": lambda c: c.execute_pet_action("pat_butt"),
	"pet_back": lambda c: c.execute_pet_action("pet_back"),
	"pet_belly": lambda c: c.execute_pet_action("pet_belly"),
	"give_catnip": lambda c: c.give_catnip(),
	"feed_meal": lambda c: c.feed_meal(),
	"shake_treat": lambda c: c.shake_treat_bag(),
	"care_routine": lambda c: c.care_routine(),
	"groom_body": lambda c: c.groom_body(),
	"health_check": lambda c: c.health_check(),
	"care_checklist": lambda c: c.read_care_checklist(),
	"respond_knead": lambda c: c.respond_knead(),
	"accept_play_invite": lambda c: c.accept_play_invite(),
	"toggle_lounge_together": lambda c: c.toggle_lounge_together(5),
	"toggle_sleep_purr": lambda c: c.toggle_sleep_purr(15),
	"toggle_pomodoro": lambda c: c.toggle_pomodoro(25),
	"open_event_log": lambda c: c.open_event_log_file(),
	"use_litter_box": lambda c: life_service.use_litter_box(c),
	"scoop_litter": lambda c: life_service.scoop_litter_and_clean(c),
	"brush_hairball": lambda c: life_service.brush_and_check_hairball(c),
	"clean_hairball": lambda c: life_service.clean_hairball(c),
	"replay_album": lambda c: life_service.replay_latest_album(c),
	"list_album": lambda c: life_service.list_sound_album(c),
	"alarm_dismiss": lambda c: life_service.dismiss_wake_alarm(c),
	"alarm_off": lambda c: life_service.set_wake_alarm(c, 7, 30, False),
	"slow_blink": lambda c: life_service.slow_blink_with_cat(c),
	"listen_dream": lambda c: life_service.listen_cat_dream(c),
	"ask_off_chair": lambda c: life_service.ask_cat_off_chair(c),
	"play_delivery_box": lambda c: life_service.play_delivery_box(c),
	"vet_carrier": lambda c: life_service.trigger_vet_carrier(c),
	"ghost_corner": lambda c: life_service.trigger_ghost_corner(c),
	"festival_check": lambda c: life_service.trigger_festival_check(c),
	"second_cat": lambda c: life_service.adopt_or_play_second_cat(c),
	"neighbor_cat": lambda c: life_service.trigger_neighbor_cat(c),
	"export_guest": lambda c: life_service.export_guest_card(c),
	"toggle_aging": lambda c: life_service.toggle_aging_mode(c),
	"toggle_meeting_cam": lambda c: life_service.toggle_meeting_camera_mischief(c),
	"toggle_sedentary": lambda c: life_service.toggle_sedentary_reminder(c),
	"track_wandering": lambda c: life_service.track_wandering_cat(c),
	"play_with_loot": lambda c: life_service.play_with_loot(c),
	"read_wander_loot": lambda c: life_service.read_wander_loot_history(c),
	"check_updates": lambda c: life_service.check_for_updates_now(c),
	"toggle_auto_update": lambda c: life_service.toggle_auto_update(c),
	"switch_cat": lambda c: c.switch_active_cat(),
	"adopt_new_cat": lambda c: c.adopt_additional_cat(),
	"care_all_cats": lambda c: c.care_all_cats(),
}

# 回傳純文字或單一設定值的簡單切換與朗讀對照表：(回傳鍵名, 執行函式)
_VALUE_HANDLERS: Dict[str, Tuple[str, Callable[["CatController"], object]]] = {
	"scan_main_room": ("entries", lambda c: c.scan_main_room()),
	"toggle_door_mode": ("door_mode", lambda c: c.toggle_door_mode()),
	"toggle_room_isolation": ("room_isolation_enabled", lambda c: c.toggle_room_isolation()),
	"cycle_accessory": ("accessory", lambda c: c.cycle_accessory()),
	"daily_diary": ("narration", lambda c: c.read_daily_diary()),
	"read_memories": ("narration", lambda c: c.read_memories()),
	"read_brain_habits": ("narration", lambda c: c.read_brain_habits()),
	"cycle_ambient_narration": ("ambient_narration_mode", lambda c: c.cycle_ambient_narration_mode()),
	"query_status": ("narration", lambda c: c.query_status()),
	"read_event_log": ("narration", lambda c: c.read_recent_event_log(8)),
	"cycle_presence": ("level", lambda c: c.cycle_presence_level()),
	"cycle_companion_preset": ("preset", lambda c: c.cycle_companion_preset()),
	"toggle_meeting_mute": ("meeting_auto_mute", lambda c: c.toggle_meeting_auto_mute()),
	"cycle_weather": ("weather_mode", lambda c: c.cycle_weather_mode()),
	"toggle_narration": ("enabled", lambda c: c.toggle_narration()),
}


def build_panel_summary(ctrl: "CatController") -> str:
	"""產生互動面板上方的一行即時狀態摘要，包含位置、心情、金幣、房間規模與舒適度。"""
	with ctrl._lock:
		s = ctrl.personality.state
		now = ctrl.clock()
		spot_label = ctrl.personality.get_current_spot_label()
		extra_parts: List[str] = []
		if s.focus_mode:
			extra_parts.append(_("專注休息中"))
		elif s.hiding:
			extra_parts.append(_("躲在角落生氣中"))
		if ctrl.context.meeting_quiet and ctrl.profile.preferences.meeting_auto_mute:
			extra_parts.append(_("會議／錄音自動靜音中"))
		if s.jealous_active:
			extra_parts.append(_("吃醋討拍中"))
		if ctrl._sleep_purr_end_ts is not None:
			extra_parts.append(_("枕邊呼嚕助眠中"))
		if ctrl._lounge_together_end_ts is not None:
			extra_parts.append(_("一起窩著放空中"))
		act_mode = ctrl.personality.get_activity_mode(now)
		if act_mode == "sleeping":
			extra_parts.append(_("熟睡打盹中（睡姿：{pose}）").format(pose=ctrl.personality.get_current_sleep_pose()))
		elif act_mode == "lounging":
			extra_parts.append(_("安靜窩著放空中"))
		if ctrl.personality.has_active_play_invite(now):
			extra_parts.append(_("把球推到你手邊等你玩"))
		if ctrl.personality.is_catnip_active(now):
			extra_parts.append(_("貓薄荷微醺翻滾中"))
		elif ctrl.personality.is_sunbathing(ctrl.profile.preferences.weather_mode):
			extra_parts.append(_("曬太陽烤麵包中"))
		emo_label = ctrl.personality.get_emotional_state_label(now)
		if emo_label:
			extra_parts.append(emo_label)
		if ctrl.personality.get_circadian_phase() == "afternoon_nap" or ctrl.personality.get_emotional_state(now) == "food_coma":
			extra_parts.append(_("睡姿：{pose}").format(pose=ctrl.personality.get_current_sleep_pose()))
		if ctrl.world.state.desk_cup_knocked:
			extra_parts.append(_("桌邊杯子倒了"))
		if ctrl.brain.wariness >= 0.40:
			extra_parts.append(_("還有一點小戒心"))
		elif ctrl.brain.active_arc is not None:
			arc_label = ctrl.brain.get_current_activity_label()
			if arc_label:
				extra_parts.append(arc_label)
		sun_spot = ctrl.world.state.sunlight_spot
		if sun_spot in ROOM_SPOTS:
			extra_parts.append(_("陽光在{spot}").format(spot=ROOM_SPOTS[sun_spot][1]))

		extra = f"（{'、'.join(extra_parts)}）" if extra_parts else ""
		user_room_name = ROOM_LABELS.get(ctrl.world.state.user_room_id, _("桌面主房間"))
		cat_room_name = ROOM_LABELS.get(ctrl.world.state.cat_room_id, _("桌面主房間"))
		room_status = (
			_("同在{room}").format(room=cat_room_name)
			if ctrl.world.is_same_room()
			else _("你在{user_room}，貓在{cat_room}").format(user_room=user_room_name, cat_room=cat_room_name)
		)
		coins = ctrl.economy.state.coins
		zone_cnt = len([z for z in ROOM_ZONE_ORDER if ctrl.economy.is_zone_unlocked(z)])
		comfort = ctrl.economy.calculate_comfort_score(ctrl.world.state.placed_decor.values())
		cat_prefix = (
			_("第 {idx}/{total} 隻｜").format(idx=ctrl._active_cat_index + 1, total=ctrl.get_cat_count())
			if ctrl.get_cat_count() >= 2
			else ""
		)
		return _("{cat_prefix}{name}目前在{spot}{extra}｜{room_status}｜心情 {mood}｜飽足 {satiety}｜貓砂 {litter}｜金幣 {coins}｜房間 {zones} 區｜舒適 {comfort}").format(
			cat_prefix=cat_prefix,
			name=ctrl.profile.name,
			spot=spot_label,
			extra=extra,
			room_status=room_status,
			mood=s.mood,
			satiety=s.satiety,
			litter=s.litter_cleanliness,
			coins=coins,
			zones=zone_cnt,
			comfort=comfort,
		)


def _format_timer_label(end_ts: float | None, now: float, active_fmt: str, idle_label: str) -> str:
	"""格式化倒數計時功能的切換文字（番茄鐘、呼嚕助眠、一起放空）。"""
	if end_ts is None:
		return idle_label
	remain = max(1, int(round((end_ts - now) / 60.0)))
	return active_fmt.format(min=remain)


def build_menu_actions(ctrl: "CatController", tab: str = "daily") -> List[Tuple[str, str]]:
	"""產生防迷路三分頁清單：日常逗貓／房間商店／生活與設定，並自動把急事置頂。"""
	if tab == "shop":
		return shop_service.get_shop_menu_items(ctrl)

	with ctrl._lock:
		s = ctrl.personality.state
		now = ctrl.clock()
		prefs = ctrl.profile.preferences

		feed_label = _("餵正餐（乾乾與喝水）") + (_("（肚子餓了！）") if s.satiety <= 30 else "")
		treat_label = _("搖零食袋") + (_("（目前吃太飽）") if s.satiety >= ctrl.personality.SATIETY_REFUSAL_THRESHOLD else "")
		focus_label = _("關閉專注模式") if s.focus_mode else _("開啟專注模式（暫停打擾）")

		pomo_label = _format_timer_label(ctrl._pomodoro_end_ts, now, _("取消陪工番茄鐘（剩約 {min} 分鐘）"), _("開啟 25 分鐘陪工番茄鐘"))
		sleep_label = _format_timer_label(ctrl._sleep_purr_end_ts, now, _("關閉枕邊呼嚕助眠（剩約 {min} 分鐘）"), _("開啟 15 分鐘枕邊呼嚕助眠"))
		lounge_label = _format_timer_label(ctrl._lounge_together_end_ts, now, _("結束一起窩著放空（剩約 {min} 分鐘）"), _("跟牠一起窩著放空 5 分鐘"))

		if ctrl.personality.is_catnip_active(now):
			catnip_label = _("撒一點貓薄荷（微醺中！）")
		elif s.last_catnip_date == ctrl.personality.date_provider():
			catnip_label = _("撒一點貓薄荷（今天已用過）")
		else:
			catnip_label = _("撒一點貓薄荷（每日一次快樂草）")

		hide_seek_label = _("聽音找貓咪（牠躲起來等你找！）") if s.pending_hide_seek_spot else _("玩 3D 聽音躲貓貓")
		chat_label = _("安撫吃醋的{name}（快哄哄牠！）").format(name=ctrl.profile.name) if s.jealous_active else _("跟牠聊兩句（聽牠回嘴）")

		daily_items: List[Tuple[str, str]] = [
			("call", _("呼叫牠過來")),
			("listen_room", _("靜靜聽房間與窗外現況")),
			("scan_main_room", _("3D 聽覺掃描主房間擺設")),
			("chat_cat", chat_label),
			("open_pet_dialog", _("摸貓貓（頭頂、下巴、背上、肚子、拍屁股、碰碰鼻子）")),
			("whisper_cat", _("跟{name}說一句悄悄話（樹洞安慰）").format(name=ctrl.profile.name)),
			("give_catnip", catnip_label),
			("feed_meal", feed_label),
			("shake_treat", treat_label),
			("tidy_room", care_service.get_tidy_label(ctrl)),
			("groom_body", care_service.get_body_care_label(ctrl)),
			("health_check", _("健康檢查（摸肚子量體重）")),
			("care_checklist", _("聽今天的照顧清單（待辦與已完成）")),
			("open_cuddle", _("抱進懷裡跟節奏順毛")),
			("open_wand_game", _("玩 3D 逗貓棒小遊戲（最高 {best} 分）").format(best=s.wand_best_score)),
			("open_fetch_game", _("玩 3D 你丟我撿（最高連擊 {best}）").format(best=s.fetch_best_streak)),
			("open_hide_seek", hide_seek_label),
			("toggle_lounge_together", lounge_label),
			("slow_blink", _("慢眨眼（信任暗號）")),
			("play_delivery_box", _("玩網購空紙箱")),
			("vet_carrier", _("找到貓帶去看獸醫") if ctrl.life.vet_carrier_out else _("拿外出籠看獸醫")),
			("replay_album", _("重播聲音相簿（{n} 則）").format(n=len(ctrl.life.album.entries))),
			("track_wandering", _("追蹤外出路徑")),
			("play_with_loot", _("拿戰利品陪牠玩（{n} 件）").format(n=len(ctrl.life.loot_inventory))),
			("read_wander_loot", _("聽街區圖鑑（{n} 種）").format(n=len(ctrl.life.loot_codex))),
		]
		if ctrl.get_cat_count() < ctrl.get_max_cat_slots():
			daily_items.insert(0, ("adopt_new_cat", _("領養第 {n} 隻貓（有空房）").format(n=ctrl.get_cat_count() + 1)))
		if ctrl.get_cat_count() >= 2:
			daily_items.insert(0, ("care_all_cats", _("一起打理全部 {n} 隻貓").format(n=ctrl.get_cat_count())))
			daily_items.insert(0, ("switch_cat", _("切換貓咪（{idx}/{total}：{name}）").format(
				idx=ctrl._active_cat_index + 1,
				total=ctrl.get_cat_count(),
				name=ctrl.profile.name,
			)))
		if ctrl.life.seat_stolen:
			daily_items.insert(0, ("ask_off_chair", _("請牠讓座（椅子被佔）")))
		if ctrl.life.vet_carrier_out:
			daily_items = [("vet_carrier", _("找到貓帶去看獸醫"))] + [it for it in daily_items if it[0] != "vet_carrier"]
		for item_id, spec in CONSUMABLE_CATALOG.items():
			qty = ctrl.economy.state.consumables.get(item_id, 0)
			if qty > 0:
				daily_items.append((f"use_consumable:{item_id}", _("使用 {name}（庫存 {qty} 份）").format(name=spec.name, qty=qty)))

		if ctrl.personality.has_active_play_invite(now):
			daily_items.insert(0, ("accept_play_invite", _("接住{name}推來的球回丟！（牠正等你玩）").format(name=ctrl.profile.name)))
		if care_service.is_knead_active(ctrl, now):
			daily_items.insert(0, ("respond_knead", _("回應{name}的踩奶討摸！（牠正在你腿上）").format(name=ctrl.profile.name)))

		urgent_ids: List[str] = []
		if s.jealous_active:
			urgent_ids.append("chat_cat")
		if s.pending_hide_seek_spot:
			urgent_ids.append("open_hide_seek")
		if ctrl.personality.has_active_play_invite(now):
			urgent_ids.append("accept_play_invite")
		if care_service.is_knead_active(ctrl, now):
			urgent_ids.append("respond_knead")
		if s.satiety <= 30:
			urgent_ids.append("feed_meal")
		if care_service.needs_tidy(ctrl):
			urgent_ids.append("tidy_room")
		if care_service.is_body_care_urgent(ctrl):
			urgent_ids.append("groom_body")

		if urgent_ids:
			urgent_map = dict(daily_items)
			daily_items = [(aid, urgent_map[aid]) for aid in urgent_ids if aid in urgent_map] + [
				(aid, lbl) for aid, lbl in daily_items if aid not in urgent_ids
			]

		if ctrl._lounge_together_end_ts is not None:
			daily_items = [("toggle_lounge_together", lounge_label)] + [it for it in daily_items if it[0] != "toggle_lounge_together"]
		if ctrl._pomodoro_end_ts is not None:
			daily_items.insert(0, ("toggle_pomodoro", pomo_label))
		if ctrl._sleep_purr_end_ts is not None:
			daily_items.insert(0, ("toggle_sleep_purr", sleep_label))
		if ctrl.life.alarm.ringing:
			daily_items.insert(0, ("alarm_dismiss", _("我起床了（安撫關鬧鐘）")))

		# 移除與 NVDA 設定頁重複的 9 個設定切換項，這裡只留互動、日常與查詢，每項皆 ≤ 10 字
		life_items: List[Tuple[str, str]] = [
			("open_room_decor", _("佈置房間")),
			("open_tricks", _("教牠才藝")),
			("say_good_night", _("說晚安")),
			("cycle_accessory", _("換配飾")),
			("toggle_sleep_purr", sleep_label),
			("toggle_pomodoro", pomo_label),
			("daily_diary", _("聽日記")),
			("read_memories", _("聽回憶錄")),
			("read_brain_habits", _("聽牠心思")),
			("query_status", _("看狀態")),
			("read_event_log", _("聽紀錄")),
			("toggle_focus", _("關專注模式") if s.focus_mode else _("開專注模式")),
			("alarm_set", _("設鬧鐘（{s}）").format(s=ctrl.life.alarm.format_time() if ctrl.life.alarm.enabled else _("關"))),
			("alarm_dismiss", _("我起床了")),
			("alarm_off", _("關鬧鐘")),
			("toggle_aging", _("老貓模式：{s}").format(s=_("開") if ctrl.life.aging_enabled else _("關"))),
			("toggle_meeting_cam", _("開會偷露臉：{s}").format(s=_("開") if ctrl.life.meeting_camera_mischief else _("關"))),
			("toggle_sedentary", _("久坐提醒：{s}").format(s=_("開") if ctrl.life.sedentary_reminder_enabled else _("關"))),
			("export_guest", _("匯出作客檔")),
			("adopt_new_cat", _("領養新貓（{cur}/{max}區）").format(cur=ctrl.get_cat_count(), max=ctrl.get_max_cat_slots())),
			("check_updates", _("檢查更新")),
			("toggle_auto_update", _("自動抓更新：{s}").format(s=_("開") if ctrl.life.auto_update_enabled else _("關"))),
			("rename_cat", _("幫貓改名")),
		]

		if tab == "life":
			return life_items
		if tab == "all":
			return daily_items + shop_service.get_shop_menu_items(ctrl) + [
				item for item in life_items if item[0] not in ("toggle_pomodoro", "toggle_sleep_purr")
			]
		return daily_items


def dispatch_menu_action(ctrl: "CatController", action_id: str) -> Dict[str, object]:
	"""以表驅動分派互動清單選取的動作，並回傳標準化的面板控制旗標。"""
	if (
		action_id == "shop_wallet_info"
		or action_id.startswith("buy_")
		or action_id.startswith("upgrade_facility:")
		or action_id.startswith("use_consumable:")
	):
		return {"should_close": False, "needs_rename_prompt": False, **shop_service.execute_shop_action(ctrl, action_id)}

	if action_id in _DIALOG_PROMPT_FLAGS:
		# 初到新家真實磨合守門：害羞／警戒型信任不足時先溫柔引導新手，不直接開摸貓或劇烈遊戲
		if action_id in ("open_pet_dialog", "open_cuddle"):
			gated = life_service.check_new_home_gate(ctrl, "touch")
			if gated is not None:
				return {"action": action_id, "should_close": False, **gated}
		elif action_id in ("open_wand_game", "open_fetch_game", "open_hide_seek"):
			gated = life_service.check_new_home_gate(ctrl, "play")
			if gated is not None:
				return {"action": action_id, "should_close": False, **gated}
		return {"action": action_id, "should_close": False, _DIALOG_PROMPT_FLAGS[action_id]: True}

	if action_id == "toggle_focus":
		res = ctrl.toggle_focus_mode()
		return {
			"action": action_id,
			"should_close": res.get("outcome") == "focus_on",
			"needs_rename_prompt": False,
			**res,
		}

	if action_id in _DICT_HANDLERS:
		return {"action": action_id, "should_close": False, "needs_rename_prompt": False, **_DICT_HANDLERS[action_id](ctrl)}

	if action_id in _VALUE_HANDLERS:
		key, fn = _VALUE_HANDLERS[action_id]
		return {"action": action_id, "should_close": False, "needs_rename_prompt": False, key: fn(ctrl)}

	return {"action": action_id, "should_close": False, "needs_rename_prompt": False}
