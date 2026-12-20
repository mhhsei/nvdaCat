"""進階生活功能服務層：比照 care_service／shop_service 慣例，將 22 項新功能掛接到 CatController。

所有函式皆接收 ``ctrl: CatController``，在既有鎖保護下更新狀態、播放 3D 音效、
記錄聲音相簿並標記存檔，讓 interactions.py 維持精簡清楚。
"""

from __future__ import annotations

import datetime
import os
from typing import TYPE_CHECKING, Dict, List, Optional

from .cat_profile import ROOM_SPOTS, SPOT_ACOUSTICS
from .life_features import (
	BED_UNDER_SPOT,
	CARDBOARD_SPOT,
	DOOR_SPOT,
	LAP_SPOT,
	LITTER_SPOT,
	MAT_SPOT,
	NEIGHBOR_CAT_PROFILES,
	PC_VENT_SPOT,
	WALL_CORNER_SPOT,
	WINDOW_SILL_SPOT,
	build_shutdown_farewell,
	build_startup_greeting,
	detect_season_and_festival,
	evaluate_slow_blink,
	export_visiting_profile_json,
	parse_visiting_profile_json,
)
from .wander_service import EMPTY_HANDED_LINES

if TYPE_CHECKING:
	from .interactions import CatController

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


def _effective_pitch(ctrl: "CatController") -> float:
	"""結合天生聲線音高與目前生命階段（幼貓較高、老貓較低）。"""
	stage_spec = ctrl.life.get_life_stage_spec(ctrl.personality.state.companionship_days)
	return float(ctrl.profile.effective_voice_pitch) * float(stage_spec["pitch_mult"])


def _spot_pos(spot: str) -> tuple[float, float]:
	"""安全取得房間座標，找不到時回到書桌右側。"""
	entry = ROOM_SPOTS.get(spot) or ROOM_SPOTS.get("desk_right")
	if entry is None:
		return (0.0, 0.5)
	return entry[0]


def record_album_moment(
	ctrl: "CatController",
	entry_id: str,
	title: str,
	cue: str,
	description: str,
	spot: str = LAP_SPOT,
	unique: bool = True,
) -> bool:
	"""把難得的一刻收錄進聲音相簿。"""
	added = ctrl.life.album.record(
		entry_id=entry_id,
		title=title,
		cue=cue,
		description=description,
		date_str=ctrl.personality.date_provider(),
		spot=spot,
		pitch_mult=_effective_pitch(ctrl),
		unique=unique,
	)
	if added:
		ctrl.mark_dirty()
	return added


def _trust_note(ctrl: "CatController", amount: int) -> str:
	"""若貓咪仍在初到新家適應期，溫柔互動會推進信任度並回傳附加提示。"""
	note = ctrl.life.new_home.build_trust(amount)
	if not note:
		return ""
	if ctrl.life.new_home.graduated:
		record_album_moment(
			ctrl,
			"new_home_graduated",
			_("第一次放心走出床底"),
			"trill_greet",
			note,
			spot=LAP_SPOT,
		)
	return " " + note


def use_litter_box(ctrl: "CatController") -> Dict[str, object]:
	"""貓砂盆與鏟屎：讓貓咪去上廁所，太久沒鏟就會尿在腳踏墊上。"""
	with ctrl._lock:
		now = ctrl.clock()
		res = ctrl.life.litter.use_litter(ctrl.personality.state.litter_cleanliness, now)
		if res["on_mat"]:
			ctrl.personality.state.mood = max(0, ctrl.personality.state.mood - 6)
		else:
			ctrl.personality.state.litter_cleanliness = max(0, ctrl.personality.state.litter_cleanliness - 18)
		spot = str(res["spot"])
		ctrl.audio.play(
			str(res["cue"]),
			position=_spot_pos(spot),
			voice_pitch=_effective_pitch(ctrl),
			acoustic_env=SPOT_ACOUSTICS.get(spot, "room_reverb"),
		)
		ctrl._speak(str(res["narration"]), force=True)
		ctrl.mark_dirty()
		return res


def scoop_litter_and_clean(ctrl: "CatController") -> Dict[str, object]:
	"""鏟屎並順手把被尿到的腳踏墊清乾淨。"""
	with ctrl._lock:
		now = ctrl.clock()
		cleared = ctrl.life.litter.scoop(now)
		ctrl.personality.state.litter_cleanliness = 100
		ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 5)
		ctrl.audio.play("litter_scoop", position=_spot_pos(LITTER_SPOT), voice_pitch=_effective_pitch(ctrl))
		if cleared["had_accident"]:
			msg = _("已經幫你把貓砂盆鏟乾淨，連腳踏墊也刷洗好了！牠聞了聞乾淨的砂盆，滿意地喵了一聲。")
		else:
			msg = _("喀啦喀啦～貓砂盆鏟得乾乾淨淨，牠現在上廁所會很開心！")
		msg += _trust_note(ctrl, 8)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"had_accident": cleared["had_accident"], "narration": msg}


def brush_and_check_hairball(ctrl: "CatController") -> Dict[str, object]:
	"""幫貓咪梳毛預防毛球；如果地毯上已經有毛球也會提醒清理。"""
	with ctrl._lock:
		now = ctrl.clock()
		ctrl.life.hairball.brush(now)
		ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 6)
		ctrl.audio.play("brush_fur", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = _("輕輕幫{name}梳掉一堆鬆毛，呼嚕呼嚕超舒服！換毛季也不怕半夜吐毛球囉。").format(
			name=ctrl.profile.name,
		)
		if ctrl.life.hairball.carpet_hairball:
			msg += _(" 提醒：地毯上還有一顆之前吐的毛球等你清掉。")
		msg += _trust_note(ctrl, 12)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"narration": msg}


def clean_hairball(ctrl: "CatController") -> Dict[str, object]:
	"""清理地毯上的毛球，免得之後又踩到。"""
	with ctrl._lock:
		had = ctrl.life.hairball.clean()
		if had:
			msg = _("已經把地毯上的毛球清乾淨、擦好了，不用再擔心赤腳踩到啦！")
		else:
			msg = _("地毯乾乾淨淨的，目前沒有毛球。")
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"had_hairball": had, "narration": msg}


def replay_latest_album(ctrl: "CatController") -> Dict[str, object]:
	"""重播聲音相簿裡最新一則珍貴回憶。"""
	with ctrl._lock:
		entry = ctrl.life.album.get_latest()
		if entry is None:
			msg = _("聲音相簿還是空的。多跟{name}互動，難得的時刻會自動幫你錄下來！").format(
				name=ctrl.profile.name,
			)
			ctrl._speak(msg, force=True)
			return {"has_entry": False, "narration": msg}
		ctrl.audio.play(
			entry.cue,
			position=_spot_pos(entry.spot),
			voice_pitch=entry.pitch_mult,
			acoustic_env=SPOT_ACOUSTICS.get(entry.spot, "intimate"),
		)
		msg = _("聲音相簿共 {cnt} 則，重播最新回憶「{title}」（{date}）：{desc}").format(
			cnt=len(ctrl.life.album.entries),
			title=entry.title,
			date=entry.recorded_at,
			desc=entry.description,
		)
		ctrl._speak(msg, force=True)
		return {"has_entry": True, "entry_id": entry.entry_id, "narration": msg}


def list_sound_album(ctrl: "CatController") -> Dict[str, object]:
	"""朗讀聲音相簿裡收錄的所有難得回憶。"""
	with ctrl._lock:
		entries = ctrl.life.album.entries
		if not entries:
			msg = _("聲音相簿目前還沒有收藏回憶。")
		else:
			recent = entries[-6:]
			summary = "；".join(f"{e.title}（{e.recorded_at}）" for e in recent)
			msg = _("聲音相簿共收藏 {cnt} 則回憶，最近幾則是：{summary}").format(
				cnt=len(entries),
				summary=summary,
			)
		ctrl._speak(msg, force=True)
		return {"count": len(entries), "narration": msg}


def parse_alarm_time_text(raw_text: str) -> Optional[tuple[int, int]]:
	"""解析使用者輸入的鬧鐘時間字串，支援 07:30、7:30、7：30 或 0730。"""
	cleaned = (raw_text or "").strip().replace("：", ":")
	if not cleaned:
		return None
	if ":" in cleaned:
		parts = cleaned.split(":")
		if len(parts) != 2:
			return None
		hour_s, min_s = parts[0].strip(), parts[1].strip()
	elif len(cleaned) in (3, 4) and cleaned.isdigit():
		hour_s, min_s = cleaned[:-2], cleaned[-2:]
	else:
		return None
	if not (hour_s.isdigit() and min_s.isdigit()):
		return None
	hour = int(hour_s)
	minute = int(min_s)
	if not (0 <= hour <= 23 and 0 <= minute <= 59):
		return None
	return hour, minute


def set_wake_alarm_from_text(ctrl: "CatController", raw_text: str) -> Dict[str, object]:
	"""由文字輸入設定清晨踩臉鬧鐘；格式不符時友善提示而不崩潰。"""
	parsed = parse_alarm_time_text(raw_text)
	if parsed is None:
		msg = _("時間格式看不懂，請輸入像 07:30 或 23:15 這樣的 24 小時制時間。")
		ctrl._speak(msg, force=True)
		return {"ok": False, "narration": msg}
	hour, minute = parsed
	res = set_wake_alarm(ctrl, hour, minute, True)
	return {"ok": True, **res}


def set_wake_alarm(ctrl: "CatController", hour: int, minute: int, enabled: bool = True) -> Dict[str, object]:
	"""設定清晨踩臉鬧鐘時間。"""
	with ctrl._lock:
		ctrl.life.alarm.set_time(hour, minute, enabled=enabled)
		if enabled:
			msg = _("已設定清晨踩臉鬧鐘：{time}。到點牠會先叫你，賴床就準備被肉球踩臉吧！").format(
				time=ctrl.life.alarm.format_time(),
			)
		else:
			msg = _("已關閉清晨踩臉鬧鐘。")
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"enabled": enabled, "time": ctrl.life.alarm.format_time(), "narration": msg}


def dismiss_wake_alarm(ctrl: "CatController") -> Dict[str, object]:
	"""解除正在響的清晨踩臉鬧鐘。"""
	with ctrl._lock:
		was = ctrl.life.alarm.dismiss()
		if was:
			ctrl.audio.play("trill_greet", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
			msg = _("早安！鬧鐘已解除，{name}滿意地從你頭上跳下來蹭蹭你。").format(name=ctrl.profile.name)
		else:
			msg = _("目前沒有鬧鐘在響，{name}繼續陪你。").format(name=ctrl.profile.name)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"was_ringing": was, "narration": msg}


def slow_blink_with_cat(ctrl: "CatController") -> Dict[str, object]:
	"""對貓咪慢慢眨眼，依親密度決定牠會不會溫柔回眨。"""
	with ctrl._lock:
		res = evaluate_slow_blink(ctrl.personality.state.affinity, ctrl.profile.name, ctrl.rng)
		ctrl.personality.state.affinity = min(100, ctrl.personality.state.affinity + int(res["affinity_delta"]))
		ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + int(res["mood_delta"]))
		ctrl.audio.play(str(res["cue"]), position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = str(res["narration"]) + _trust_note(ctrl, 15 if res["reciprocated"] else 6)
		if res["reciprocated"]:
			record_album_moment(
				ctrl,
				"first_slow_blink",
				_("第一次回你慢眨眼"),
				"purr_soft",
				msg,
				spot=LAP_SPOT,
			)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {**res, "narration": msg}


def listen_cat_dream(ctrl: "CatController") -> Dict[str, object]:
	"""安靜靠近聽熟睡的貓咪做夢、腳抽動與說夢話。"""
	with ctrl._lock:
		ctrl.life.dreaming_active = True
		ctrl.life.last_dream_ts = ctrl.clock()
		dreams = (
			_("牠睡著時小肉球抽動了一下，含糊地「咪嗚……」像在夢裡抓蝴蝶。"),
			_("牠在睡夢中發出細細的「布嚕」聲，尾巴尖一抖一抖的，大概夢到吃肉泥了。"),
			_("牠把臉埋進前爪裡，腿輕輕蹬了兩下，好像在夢裡跟逗貓棒大戰。"),
		)
		msg = ctrl.rng.choice(dreams)
		ctrl.life.dream_summary = msg
		ctrl.personality.state.affinity = min(100, ctrl.personality.state.affinity + 2)
		ctrl.audio.play("dream_mumble", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl), acoustic_env="intimate")
		record_album_moment(ctrl, "first_cat_dream", _("第一次聽牠說夢話"), "dream_mumble", msg, spot=LAP_SPOT)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"event": "dream_talk", "narration": msg}


def ask_cat_off_chair(ctrl: "CatController") -> Dict[str, object]:
	"""請搶走椅子的貓咪溫柔讓位。"""
	with ctrl._lock:
		if not ctrl.life.seat_stolen:
			msg = _("椅子目前空著，{name}沒有佔你的位置。").format(name=ctrl.profile.name)
			ctrl._speak(msg, force=True)
			return {"was_stolen": False, "narration": msg}
		ctrl.life.seat_stolen = False
		ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 2)
		ctrl.audio.play("meow_complain", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = _("你輕輕把{name}抱起來，牠小聲抱怨「唔喵～」才不情願地把熱呼呼的椅子還給你。").format(name=ctrl.profile.name)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"was_stolen": True, "narration": msg}


def play_delivery_box(ctrl: "CatController") -> Dict[str, object]:
	"""拆網購空紙箱或讓貓咪在紙箱裡翻滾。"""
	with ctrl._lock:
		today = datetime.date.fromisoformat(ctrl.personality.date_provider())
		if not ctrl.life.delivery.active_box:
			arrived = ctrl.life.delivery.deliver_if_due(today, ctrl.rng)
			if arrived is not None:
				ctrl.audio.play("box_rustle", position=_spot_pos(CARDBOARD_SPOT), voice_pitch=_effective_pitch(ctrl))
				ctrl._speak(str(arrived["narration"]), force=True)
				ctrl.mark_dirty()
				return arrived
		res = ctrl.life.delivery.play_in_box()
		if res.get("has_box"):
			ctrl.audio.play("box_rustle", position=_spot_pos(CARDBOARD_SPOT), voice_pitch=_effective_pitch(ctrl))
			ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 5)
		ctrl._speak(str(res["narration"]), force=True)
		ctrl.mark_dirty()
		return res


def check_new_home_gate(ctrl: "CatController", action_kind: str) -> Optional[Dict[str, object]]:
	"""初到新家真實磨合檢查：害羞／警戒型在信任度不足時會縮回去，並用白話教新手怎麼拉近距離。

	``action_kind`` 支援 ``play``（需信任 50% 以上）與 ``touch``（需滿 100% 畢業）。
	若貓咪已適應或屬於社牛型，回傳 ``None`` 直接放行。
	"""
	nh = ctrl.life.new_home
	if not nh.active or nh.graduated:
		return None
	if action_kind == "play" and nh.trust_score >= 50:
		note = _trust_note(ctrl, 12)
		if note:
			ctrl.mark_dirty()
		return None
	if action_kind == "play":
		ctrl.audio.play("step_soft", position=_spot_pos(BED_UNDER_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = _("{name}剛到新家還會怕（信任 {pct}%），現在玩遊戲會嚇到牠。先餵飯、對牠慢慢眨眼，信任到 50% 牠就敢出來玩囉！").format(
			name=ctrl.profile.name,
			pct=nh.trust_score,
		)
		ctrl._speak(msg, force=True)
		return {"outcome": "blocked_by_new_home", "trust": nh.trust_score, "narration": msg}
	if action_kind == "touch":
		ctrl.audio.play("step_soft", position=_spot_pos(BED_UNDER_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = _("{name}還在適應新家（信任 {pct}%），直接摸牠會縮回去喔！先餵飯、整理房間或對牠慢眨眼，滿 100% 就會放心給你抱抱。").format(
			name=ctrl.profile.name,
			pct=nh.trust_score,
		)
		ctrl._speak(msg, force=True)
		return {"outcome": "blocked_by_new_home", "trust": nh.trust_score, "narration": msg}
	return None


def trigger_vet_carrier(ctrl: "CatController") -> Dict[str, object]:
	"""完整看獸醫閉環：拿出外出籠（躲貓貓）→ 找到帶去健檢打預防針（30 天健康保護）→ 回家點心安撫。"""
	with ctrl._lock:
		now = ctrl.clock()
		if ctrl.life.vet_carrier_out:
			# 第二階段：找到貓並帶去健檢打預防針，獲得 30 天健康保護（不易吐毛球不適）
			ctrl.life.vet_carrier_out = False
			ctrl.life.vet_hide_spot = ""
			ctrl.personality.state.pending_hide_seek_spot = None
			ctrl.life.vet_protected_until_ts = now + 30 * 86400.0
			ctrl.life.vet_visits_done += 1
			fee = 30
			if ctrl.economy.state.coins >= fee:
				ctrl.economy.state.coins -= fee
				ctrl.economy.state.total_coins_spent += fee
				fee_note = _("（健檢費 {fee} 金幣）").format(fee=fee)
			else:
				fee_note = _("（獸醫伯伯愛心免費義診）")
			ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 6)
			ctrl.personality.state.affinity = min(100, ctrl.personality.state.affinity + 3)
			ctrl.audio.play("trill_greet", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
			msg = _("順利把{name}從角落抱出來看完獸醫打完預防針{fee}！回家吃點心安撫後，接下來 30 天更健康不易生病。").format(
				name=ctrl.profile.name,
				fee=fee_note,
			)
			record_album_moment(ctrl, "first_vet_check", _("第一次勇敢看完獸醫"), "trill_greet", msg, spot=LAP_SPOT)
			ctrl._speak(msg, force=True)
			ctrl.mark_dirty()
			return {"found": True, "vet_done": True, "protected_days": 30, "narration": msg}
		spot = ctrl.rng.choice([BED_UNDER_SPOT, CARDBOARD_SPOT, WALL_CORNER_SPOT])
		ctrl.life.vet_carrier_out = True
		ctrl.life.vet_hide_spot = spot
		ctrl.personality.state.pending_hide_seek_spot = spot
		ctrl.audio.play("startled_run", position=_spot_pos(spot), voice_pitch=_effective_pitch(ctrl))
		msg = _("喀啦！你一拿出看獸醫的外出籠，{name}瞬間原地起飛躲起來了！快找到牠再按一次帶去健檢打針。").format(
			name=ctrl.profile.name,
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"found": False, "vet_done": False, "hide_spot": spot, "narration": msg}


def trigger_ghost_corner(ctrl: "CatController") -> Dict[str, object]:
	"""觸發貓咪盯著空牆角低吼炸毛的 3D 神秘時刻。"""
	with ctrl._lock:
		ctrl.life.ghost_corner_active = True
		ctrl.life.last_ghost_ts = ctrl.clock()
		ctrl.audio.play(
			"ghost_growl",
			position=_spot_pos(WALL_CORNER_SPOT),
			voice_pitch=_effective_pitch(ctrl),
			acoustic_env="room_reverb",
		)
		msg = _("{name}突然背毛炸起，死死盯著空無一物的牆角發出低沉「嗚嗚……」吼聲，害房間氣氛有點毛毛的！").format(
			name=ctrl.profile.name,
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"event": "ghost_corner", "narration": msg}


def trigger_festival_check(ctrl: "CatController") -> Dict[str, object]:
	"""手動檢查並觸發當季／節日互動（聖誕樹掉鈴鐺、過年鞭炮、冬天散熱口取暖）。"""
	with ctrl._lock:
		today = datetime.date.fromisoformat(ctrl.personality.date_provider())
		cpu = float(getattr(ctrl.world.state, "pc_heat_warm", False) and 70.0 or 30.0)
		ev = ctrl.life.season.trigger_festival_event(today, cpu, ctrl.clock(), ctrl.rng)
		if ev is None:
			season, fest = detect_season_and_festival(today)
			msg = _("目前季節是 {season}（節日：{fest}），{name}乖乖在房間裡感受天氣變化。").format(
				season=season,
				fest=fest,
				name=ctrl.profile.name,
			)
			ctrl._speak(msg, force=True)
			return {"event": "season_idle", "narration": msg}
		spot = str(ev["spot"])
		ctrl.audio.play(str(ev["cue"]), position=_spot_pos(spot), voice_pitch=_effective_pitch(ctrl))
		if ev["event"] == "christmas_tree_bell":
			record_album_moment(ctrl, "christmas_bell", _("聖誕樹扯掉鈴鐺"), "christmas_bell_roll", str(ev["narration"]), spot=BED_UNDER_SPOT)
		ctrl._speak(str(ev["narration"]), force=True)
		ctrl.mark_dirty()
		return ev


def can_adopt_second_cat(ctrl: "CatController") -> tuple[bool, str]:
	"""檢查是否已達到領養第二隻貓的溫馨條件：過了新家適應期，且親密度滿 60 或房間已擴建達 2 區。"""
	if ctrl.life.new_home.active and not ctrl.life.new_home.graduated:
		return False, _("{name}還在適應新家（信任 {pct}%），等牠完全安心了再帶新室友回家吧！").format(
			name=ctrl.profile.name,
			pct=ctrl.life.new_home.trust_score,
		)
	aff = ctrl.personality.state.affinity
	zones = len(ctrl.economy.state.unlocked_zones)
	if aff < 60 and zones < 2:
		return False, _("先跟{name}多培養感情（目前親密度 {aff}/60），或把房間擴建到 2 區以上，就能領養第二隻貓囉！").format(
			name=ctrl.profile.name,
			aff=aff,
		)
	return True, ""


def adopt_or_play_second_cat(
	ctrl: "CatController",
	custom_name: str = "",
	bypass_gate: bool = False,
) -> Dict[str, object]:
	"""領養第二隻室友貓（具溫馨門檻），或讓兩隻貓在 3D 左右雙聲源互動並累積雙貓感情值。"""
	with ctrl._lock:
		if not ctrl.life.second_cat.adopted:
			if not bypass_gate:
				ok, reason = can_adopt_second_cat(ctrl)
				if not ok:
					ctrl._speak(reason, force=True)
					return {"adopted_now": False, "blocked_by_gate": True, "narration": reason}
			chosen = custom_name.strip() or _("麻糬")
			ctrl.life.second_cat.adopt(chosen, ctrl.personality.date_provider())
			ctrl.audio.play("meow_curious", position=(-0.6, 0.5), voice_pitch=_effective_pitch(ctrl))
			ctrl.audio.play("duo_meow_duet", position=(0.7, 0.9), voice_pitch=_effective_pitch(ctrl) * 1.12)
			msg = _("歡迎第二隻室友貓「{name}」入住！兩隻貓現在各自待在房間兩端，之後會慢慢從互相觀察變好朋友。").format(
				name=ctrl.life.second_cat.name,
			)
			record_album_moment(ctrl, "second_cat_joined", _("第二隻貓入住"), "duo_meow_duet", msg, spot=WINDOW_SILL_SPOT)
			ctrl._speak(msg, force=True)
			ctrl.mark_dirty()
			return {"adopted_now": True, "second_name": ctrl.life.second_cat.name, "narration": msg}
		ev = ctrl.life.second_cat.interact_with_main(ctrl.profile.name, ctrl.rng)
		main_pos = (ctrl.personality.state.room_x, ctrl.personality.state.room_y)
		second_pos = _spot_pos(str(ev["spot"]))
		ctrl.audio.play("purr_soft" if ev["event"] == "duo_groom" else "meow_curious", position=main_pos, voice_pitch=_effective_pitch(ctrl))
		ctrl.audio.play(str(ev["cue"]), position=second_pos, voice_pitch=_effective_pitch(ctrl) * 1.12)
		ctrl._speak(str(ev["narration"]), force=True)
		ctrl.mark_dirty()
		return ev


def trigger_neighbor_cat(ctrl: "CatController") -> Dict[str, object]:
	"""讓窗外的鄰居貓現身，隔著玻璃對峙低吼開會。"""
	with ctrl._lock:
		name, trait = ctrl.rng.choice(NEIGHBOR_CAT_PROFILES)
		ctrl.life.neighbor_present = True
		ctrl.life.neighbor_name = name
		ctrl.life.last_neighbor_ts = ctrl.clock()
		ctrl.audio.play(
			"neighbor_standoff",
			position=_spot_pos(WINDOW_SILL_SPOT),
			voice_pitch=_effective_pitch(ctrl),
			acoustic_env="room_reverb",
		)
		msg = _("窗台外來了「{neighbor}」（{trait}）！{name}立刻跳上窗台跟牠隔著玻璃低吼開貓咪高峰會。").format(
			neighbor=name,
			trait=trait,
			name=ctrl.profile.name,
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"event": "neighbor_standoff", "neighbor_name": name, "narration": msg}


def export_guest_card(ctrl: "CatController") -> Dict[str, object]:
	"""匯出自家貓咪的作客 JSON 檔案，方便傳給朋友來作客一天。"""
	with ctrl._lock:
		raw = export_visiting_profile_json(
			ctrl.profile.name,
			ctrl.profile.breed.display_name,
			ctrl.personality.get_personality_signature(),
		)
		export_dir = os.path.dirname(os.path.abspath(ctrl.storage.save_path))
		os.makedirs(export_dir, exist_ok=True)
		out_path = os.path.join(export_dir, f"nvdaCat_guest_{ctrl.profile.name}.json")
		try:
			with open(out_path, "w", encoding="utf-8") as handle:
				handle.write(raw)
		except Exception as err:
			msg = _("匯出作客檔案失敗：{err}").format(err=err)
			ctrl._speak(msg, force=True)
			return {"exported": False, "narration": msg}
		msg = _("已匯出{name}的作客檔案：{path}。傳給朋友就能讓{name}去他家玩一天！").format(
			name=ctrl.profile.name,
			path=out_path,
		)
		ctrl._speak(msg, force=True)
		return {"exported": True, "path": out_path, "narration": msg}


def import_guest_card_text(ctrl: "CatController", raw_json: str) -> Dict[str, object]:
	"""從 JSON 字串匯入朋友的貓咪檔案，啟動一日作客。"""
	with ctrl._lock:
		parsed = parse_visiting_profile_json(raw_json)
		if parsed is None:
			msg = _("這份作客檔案無法讀取，請確認是正確的 JSON 格式。")
			ctrl._speak(msg, force=True)
			return {"ok": False, "narration": msg}
		ok, msg = ctrl.life.visiting.start_visit(parsed, ctrl.clock())
		if ok:
			ctrl.audio.play("duo_meow_duet", position=_spot_pos(DOOR_SPOT), voice_pitch=_effective_pitch(ctrl))
			ctrl.mark_dirty()
		ctrl._speak(msg, force=True)
		return {"ok": ok, "narration": msg}


def toggle_aging_mode(ctrl: "CatController") -> Dict[str, object]:
	"""開關老貓成長階段（絕不強制進入死亡）。"""
	with ctrl._lock:
		ctrl.life.aging_enabled = not ctrl.life.aging_enabled
		stage = ctrl.life.get_life_stage_spec(ctrl.personality.state.companionship_days)
		state_txt = _("開啟（滿 180 天會進入溫柔老貓階段，不會離世）") if ctrl.life.aging_enabled else _("關閉（永遠停留在活力滿滿的成貓）")
		msg = _("一生的成長／老貓模式已{state}。目前階段：{stage}（{desc}）。").format(
			state=state_txt,
			stage=stage["label"],
			desc=stage["description"],
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"aging_enabled": ctrl.life.aging_enabled, "stage": stage["stage_id"], "narration": msg}


def toggle_meeting_camera_mischief(ctrl: "CatController") -> Dict[str, object]:
	"""開關開會乖乖模式中的「偶爾故意走到鏡頭前」搗蛋。"""
	with ctrl._lock:
		ctrl.life.meeting_camera_mischief = not ctrl.life.meeting_camera_mischief
		txt = _("開啟（開會安靜時偶爾會偷走過鏡頭前）") if ctrl.life.meeting_camera_mischief else _("關閉（開會全程絕對乖乖安靜）")
		msg = _("開會鏡頭搗蛋已{txt}。").format(txt=txt)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"enabled": ctrl.life.meeting_camera_mischief, "narration": msg}


def toggle_sedentary_reminder(ctrl: "CatController") -> Dict[str, object]:
	"""開關久坐喝水提醒。"""
	with ctrl._lock:
		ctrl.life.sedentary_reminder_enabled = not ctrl.life.sedentary_reminder_enabled
		txt = _("開啟（連續坐太久會叫你起來喝水伸懶腰）") if ctrl.life.sedentary_reminder_enabled else _("關閉")
		msg = _("久坐喝水提醒已{txt}。").format(txt=txt)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"enabled": ctrl.life.sedentary_reminder_enabled, "narration": msg}


def toggle_auto_update(ctrl: "CatController") -> Dict[str, object]:
	"""開關每天啟動時自動從 GitHub 檢查並下載新版電子貓。"""
	with ctrl._lock:
		ctrl.life.auto_update_enabled = not ctrl.life.auto_update_enabled
		txt = _("開啟（有新版會自動抓下來問你要不要裝）") if ctrl.life.auto_update_enabled else _("關閉（改由你手動檢查）")
		msg = _("自動抓更新已{txt}。").format(txt=txt)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"enabled": ctrl.life.auto_update_enabled, "narration": msg}


def check_for_updates_now(ctrl: "CatController") -> Dict[str, object]:
	"""手動觸發背景檢查 GitHub Releases 是否有新版電子貓。"""
	with ctrl._lock:
		if not ctrl.updater.allow_network:
			msg = _("目前為離線模式，無法檢查更新。")
			ctrl._speak(msg, force=True)
			return {"started": False, "narration": msg}
		started = ctrl.updater.check_async(manual=True)
		msg = _("正在背景檢查 GitHub 有沒有新版電子貓...") if started else _("正在檢查更新中，請稍候一下。")
		ctrl._speak(msg, force=True)
		return {"started": started, "narration": msg}


def play_startup_greeting_audio(ctrl: "CatController") -> Dict[str, object]:
	"""NVDA 啟動開機迎接；若貓咪此刻不在家遊蕩則保持安靜不播貓聲。"""
	with ctrl._lock:
		if ctrl.life.is_wandering_out(ctrl.clock()):
			msg = _("NVDA 啟動了，但{name}目前溜出門在「{dest}」附近遊蕩，家裡安安靜靜的。").format(
				name=ctrl.profile.name,
				dest=ctrl.life.wander_destination or _("附近街角"),
			)
			ctrl._speak(msg, force=False)
			return {"cue": "", "away_wandering": True, "narration": msg}
		stage = ctrl.life.get_life_stage_spec(ctrl.personality.state.companionship_days)
		cue, msg = build_startup_greeting(
			ctrl.profile.name,
			ctrl.life.new_home.active,
			str(stage["label"]),
			new_home_style=ctrl.life.new_home.style,
		)
		ctrl.audio.play(cue, position=_spot_pos(DOOR_SPOT), voice_pitch=_effective_pitch(ctrl), urgent=True)
		ctrl._speak(msg, force=False)
		return {"cue": cue, "narration": msg}


def handle_returning_startup(ctrl: "CatController") -> Optional[Dict[str, object]]:
	"""處理重新啟動 NVDA 時的迎接流程，避免久別歡迎與遊蕩回家重複播兩次。"""
	with ctrl._lock:
		returned = check_wander_return(ctrl, ctrl.clock())
		if returned is not None:
			ctrl._startup_away_seconds = 0.0
			return returned
		welcome = ctrl.check_welcome_home()
		if welcome is not None:
			return welcome
		return play_startup_greeting_audio(ctrl)


def play_shutdown_farewell_audio(ctrl: "CatController") -> Dict[str, object]:
	"""NVDA 結束關機道別；若貓咪正在外面遊蕩不在家，保持完全安靜不播道別音。"""
	with ctrl._lock:
		if ctrl.life.is_wandering_out(ctrl.clock()):
			return {"cue": "", "away_wandering": True, "narration": ""}
		cue, msg = build_shutdown_farewell(ctrl.profile.name)
		ctrl.audio.play(cue, position=_spot_pos(DOOR_SPOT), voice_pitch=_effective_pitch(ctrl), urgent=True)
		return {"cue": cue, "narration": msg}


def _build_wander_timeline(
	dest: str,
	category: str,
	start_ts: float,
	end_ts: float,
	rng,
	dest_street: str = "",
	pass_street: str = "",
) -> List[Dict[str, object]]:
	"""建立一趟外出遊蕩的連續追蹤路徑節點（含真實路名與商店名），讓主人隨時知道牠在哪裡做什麼。"""
	total = max(60.0, end_ts - start_ts)
	activity_by_cat = {
		"convenience": _("在自動門邊蹭暖風、偷聞關東煮的味道"),
		"bakery": _("趴在櫥窗外深呼吸剛出爐的麵包香氣"),
		"cafe": _("蹲在椅子底下偷偷聽路人聊天、聞咖啡香"),
		"florist": _("在盆栽邊用鼻子嗅花香、撲晃動的花瓣"),
		"bookstore": _("在門口墊子上伸大懶腰，盯著來往的腳步"),
		"supermarket": _("繞著紙箱推車偵查，順便看看有沒有掉東西"),
		"restaurant": _("躲在遮雨棚下等香噴噴的空氣飄過來"),
		"pet_shop": _("趴在玻璃前盯著裡面的逗貓棒發呆"),
		"park": _("在草地邊追蝴蝶、聞風帶來的草香味"),
	}
	mid_action = activity_by_cat.get(category, _("在街角曬太陽、巡視附近的貓咪領地"))
	extra_action = rng.choice((
		_("跟路邊一隻經過的小麻雀對看了好幾秒"),
		_("跳上矮牆舔了舔前腳，確認四周很安全"),
		_("在樹影底下打了個大哈欠，慢吞吞繞圈"),
	))
	road_step = _("{street}附近").format(street=pass_street) if pass_street else _("巷口")
	shop_step = _("{street}「{dest}」附近").format(street=dest_street, dest=dest) if dest_street else dest
	return_step = _("沿著{street}回家").format(street=pass_street) if pass_street else _("回家的路上")
	return [
		{"at_ts": start_ts, "place": _("家門口"), "action": _("趁你不注意悄悄溜出門，伸了個大懶腰出發")},
		{"at_ts": start_ts + total * 0.25, "place": road_step, "action": extra_action},
		{"at_ts": start_ts + total * 0.50, "place": shop_step, "action": mid_action},
		{"at_ts": start_ts + total * 0.80, "place": return_step, "action": _("晃著尾巴慢慢往家的方向走回來")},
	]


def send_cat_wandering(ctrl: "CatController", duration_minutes: int = 12) -> Dict[str, object]:
	"""讓貓咪溜出門遊蕩探索真實地圖上的附近店家（每天上限 3 次）；外出期間家裡無貓聲。"""
	with ctrl._lock:
		now = ctrl.clock()
		today_str = ctrl.personality.date_provider()
		if ctrl.life.is_wandering_out(now):
			remain = max(1, int(round((ctrl.life.wander_until_ts - now) / 60.0)))
			msg = _("{name}正在外面「{dest}」附近遊蕩呢，大約還要 {min} 分鐘才會回家。現在家裡安安靜靜的。").format(
				name=ctrl.profile.name,
				dest=ctrl.life.wander_destination or _("附近街角"),
				min=remain,
			)
			ctrl._speak(msg, force=True)
			return {"already_out": True, "destination": ctrl.life.wander_destination, "narration": msg}

		if ctrl.life.get_today_wander_count(today_str) >= 3:
			msg = _("{name}今天已經溜出門 {n} 次了，現在不想再出去，乖乖待在家陪你。").format(
				name=ctrl.profile.name,
				n=ctrl.life.get_today_wander_count(today_str),
			)
			ctrl._speak(msg, force=True)
			return {"already_out": False, "daily_limit_reached": True, "narration": msg}

		place = ctrl.wander_map.pick_destination(ctrl.rng)
		pass_street = ctrl.wander_map.pick_street(ctrl.rng) or place.street
		dest_street = place.street or pass_street
		end_ts = now + max(60.0, float(duration_minutes) * 60.0)
		ctrl.life.wander_started_ts = now
		ctrl.life.wander_until_ts = end_ts
		ctrl.life.wander_destination = place.name
		ctrl.life.wander_category = place.category
		ctrl.life.wander_is_real_map = place.is_real_map
		ctrl.life.record_wander_trip_today(today_str)
		ctrl.life.wander_timeline = _build_wander_timeline(
			place.name,
			place.category,
			now,
			end_ts,
			ctrl.rng,
			dest_street=dest_street,
			pass_street=pass_street,
		)
		dest_display = _("{street}「{dest}」").format(street=dest_street, dest=place.name) if dest_street else _("「{dest}」").format(dest=place.name)
		# 外出期間不播任何貓聲，只口頭告訴使用者牠悄悄溜出門了
		msg = _("{name}趁你不注意溜出門去{dest}附近遊蕩囉！這段時間牠不在家，家裡會安安靜靜的，預計約 {min} 分鐘後回來。").format(
			name=ctrl.profile.name,
			dest=dest_display,
			min=duration_minutes,
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {
			"already_out": False,
			"destination": place.name,
			"category": place.category,
			"is_real_map": place.is_real_map,
			"today_count": ctrl.life.get_today_wander_count(today_str),
			"narration": msg,
		}


def track_wandering_cat(ctrl: "CatController") -> Dict[str, object]:
	"""聽取貓咪外出遊蕩的追蹤路徑，了解牠已經去過哪裡、現在正在哪裡做什麼。"""
	with ctrl._lock:
		now = ctrl.clock()
		timeline = ctrl.life.wander_timeline
		is_out = ctrl.life.is_wandering_out(now)
		if not timeline:
			msg = _("{name}目前安安穩穩在家裡，還沒有最近的外出追蹤路徑。").format(name=ctrl.profile.name)
			ctrl._speak(msg, force=True)
			return {"is_out": False, "has_timeline": False, "narration": msg}

		visited: List[str] = []
		current_place = ""
		current_action = ""
		for node in timeline:
			at_ts = float(node.get("at_ts", 0.0) or 0.0)
			if at_ts <= now or not is_out:
				place = str(node.get("place") or "")
				action = str(node.get("action") or "")
				visited.append(f"{place}（{action}）")
				current_place = place
				current_action = action

		if is_out:
			remain = max(1, int(round((ctrl.life.wander_until_ts - now) / 60.0)))
			path_txt = " → ".join(visited) if visited else _("剛溜出家門")
			msg = _("{name}目前在「{place}」：{action}。已走過路徑：{path}。預計還要約 {min} 分鐘回家。").format(
				name=ctrl.profile.name,
				place=current_place or _("附近街角"),
				action=current_action or _("正在四處探險"),
				path=path_txt,
				min=remain,
			)
		else:
			path_txt = " → ".join(visited)
			msg = _("{name}已經在家囉！回顧剛剛那趟外出路徑：{path}。").format(
				name=ctrl.profile.name,
				path=path_txt,
			)
		ctrl._speak(msg, force=True)
		return {
			"is_out": is_out,
			"has_timeline": True,
			"current_place": current_place,
			"steps_visited": len(visited),
			"narration": msg,
		}


def check_wander_return(ctrl: "CatController", now_ts: float) -> Optional[Dict[str, object]]:
	"""檢查外出遊蕩的貓咪是否該回家了；回家時依店家帶回戰利品或空手而歸。"""
	if ctrl.life.wander_until_ts <= 0.0 or now_ts < ctrl.life.wander_until_ts:
		return None
	dest = ctrl.life.wander_destination or _("附近街角")
	cat = ctrl.life.wander_category or "park"
	is_real = ctrl.life.wander_is_real_map
	ctrl.life.wander_until_ts = 0.0
	ctrl.life.wander_destination = ""

	loot = ctrl.wander_map.roll_loot(cat, ctrl.rng)
	src_label = _("真實地圖上的「{dest}」").format(dest=dest) if is_real else _("「{dest}」").format(dest=dest)
	if loot:
		entry = f"{dest}：{loot}"
		ctrl.life.wander_loot_history.append(entry)
		ctrl.life.wander_loot_history = ctrl.life.wander_loot_history[-40:]
		bonus_coins = 0
		if entry not in ctrl.life.loot_codex:
			ctrl.life.loot_codex.append(entry)
			ctrl.life.loot_inventory.append(entry)
			codex_note = _("（新收錄進街區圖鑑，共 {cnt} 種！）").format(cnt=len(ctrl.life.loot_codex))
		else:
			bonus_coins = 15
			ctrl.economy.state.coins += bonus_coins
			ctrl.economy.state.total_coins_earned += bonus_coins
			codex_note = _("（這件已經收藏過了，折換 +{c} 金幣！）").format(c=bonus_coins)
		msg = _("{name}從{src}溜回來了！嘴裡居然叼回了{loot}，得意地丟在你腳邊。{note}").format(
			name=ctrl.profile.name,
			src=src_label,
			loot=loot,
			note=codex_note,
		)
		record_album_moment(ctrl, "first_wander_loot", _("第一次遊蕩帶回戰利品"), "startup_run_greet", msg, spot=DOOR_SPOT)
	else:
		empty_line = ctrl.rng.choice(EMPTY_HANDED_LINES)
		msg = _("{name}從{src}回來了。{empty}").format(name=ctrl.profile.name, src=src_label, empty=empty_line)

	ctrl.audio.play("startup_run_greet", position=_spot_pos(DOOR_SPOT), voice_pitch=_effective_pitch(ctrl), urgent=True)
	ctrl._speak(msg, force=True)
	ctrl.mark_dirty()
	return {"event": "wander_returned", "destination": dest, "loot": loot, "is_real_map": is_real, "narration": msg}


def play_with_loot(ctrl: "CatController") -> Dict[str, object]:
	"""把從街區帶回來的戰利品拿出來給貓玩或聞香香，加心情與親密度。"""
	with ctrl._lock:
		if not ctrl.life.loot_inventory:
			msg = _("目前沒有還沒玩過的戰利品，街區圖鑑已收集 {cnt} 種（共出門 {n} 趟）。").format(
				cnt=len(ctrl.life.loot_codex),
				n=ctrl.life.wander_trip_count,
			)
			ctrl._speak(msg, force=True)
			return {"used": False, "codex_count": len(ctrl.life.loot_codex), "narration": msg}
		item = ctrl.life.loot_inventory.pop(0)
		ctrl.personality.state.mood = min(100, ctrl.personality.state.mood + 8)
		ctrl.personality.state.affinity = min(100, ctrl.personality.state.affinity + 2)
		ctrl.audio.play("box_rustle", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		ctrl.audio.play("purr_loud", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		msg = _("你拿出「{item}」陪{name}玩，牠興奮地聞了又撲，心情大好！剩餘戰利品 {left} 件，圖鑑共 {cnt} 種。").format(
			item=item,
			name=ctrl.profile.name,
			left=len(ctrl.life.loot_inventory),
			cnt=len(ctrl.life.loot_codex),
		)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"used": True, "item": item, "codex_count": len(ctrl.life.loot_codex), "narration": msg}


def read_wander_loot_history(ctrl: "CatController") -> Dict[str, object]:
	"""朗讀街區戰利品圖鑑與近期帶回紀錄。"""
	with ctrl._lock:
		codex = ctrl.life.loot_codex
		if not codex:
			msg = _("街區戰利品圖鑑還是空的（共出門 {n} 趟）。").format(n=ctrl.life.wander_trip_count)
		else:
			msg = _("街區圖鑑已收集 {cnt} 種（待玩庫存 {inv} 件），最近收集：{items}").format(
				cnt=len(codex),
				inv=len(ctrl.life.loot_inventory),
				items="；".join(codex[-6:]),
			)
		ctrl._speak(msg, force=True)
		return {"count": len(codex), "inventory": len(ctrl.life.loot_inventory), "trips": ctrl.life.wander_trip_count, "narration": msg}


# 各背景事件的真實隨機間隔（秒）：生病／吐毛球（hairball）頻率最低；重複事件已整併回原有核心
EVENT_INTERVAL_RANGES_SEC: Dict[str, tuple[float, float]] = {
	"auto_litter": (3 * 3600.0, 5 * 3600.0),
	"stolen_water": (4 * 3600.0, 9 * 3600.0),
	"seat_steal": (6 * 3600.0, 14 * 3600.0),
	"seat_nag": (180.0, 360.0),
	"wander_out": (4 * 3600.0, 8 * 3600.0),
	"second_cat_duo": (2 * 3600.0, 5 * 3600.0),
	"kitten_jump": (4 * 3600.0, 9 * 3600.0),
	"meeting_cam": (25 * 60.0, 60 * 60.0),
	"delivery_box": (5 * 86400.0, 9 * 86400.0),
	"hairball": (7 * 86400.0, 14 * 86400.0),  # 生病／不適頻率最低
}


def _schedule_next(ctrl: "CatController", event_key: str, now_ts: float, scale: float = 1.0) -> float:
	"""為指定事件排定下一次真實隨機觸發時間。"""
	low, high = EVENT_INTERVAL_RANGES_SEC[event_key]
	next_ts = now_ts + ctrl.rng.uniform(low, high) * scale
	ctrl.life.next_event_ts[event_key] = next_ts
	return next_ts


def _ensure_event_schedule(ctrl: "CatController", now_ts: float) -> None:
	"""首次啟動時先為全部背景事件排好未來時間，避免剛開機就同時連發。"""
	for key in EVENT_INTERVAL_RANGES_SEC:
		if ctrl.life.next_event_ts.get(key, 0.0) <= 0.0:
			_schedule_next(ctrl, key, now_ts)


def tick_life_features(ctrl: "CatController", now_ts: float) -> Optional[Dict[str, object]]:
	"""在背景巡檢中依真實排程時間推進遊蕩回家、鬧鐘、久坐、催睡與各類生活事件。"""
	# 0. 貓咪外出遊蕩時不在家：只檢查牠回來沒，絕對不觸發任何家裡的貓聲音！
	returned = check_wander_return(ctrl, now_ts)
	if returned is not None:
		return returned
	if ctrl.life.is_wandering_out(now_ts):
		return None

	dt = datetime.datetime.fromtimestamp(now_ts)
	today_str = ctrl.personality.date_provider()
	try:
		today_date = datetime.date.fromisoformat(today_str)
	except ValueError:
		today_date = dt.date()

	# 1. 清晨踩臉鬧鐘最優先
	alarm_ev = ctrl.life.alarm.check_trigger(dt, now_ts, today_str)
	if alarm_ev is not None:
		ctrl.audio.play(
			str(alarm_ev["cue"]),
			position=_spot_pos(str(alarm_ev["spot"])),
			voice_pitch=_effective_pitch(ctrl),
			urgent=True,
		)
		ctrl._speak(str(alarm_ev["narration"]), force=True, urgent=True)
		ctrl.mark_dirty()
		return alarm_ev

	# 專注模式或開會時尊重使用者，不發背景打擾
	if ctrl.personality.state.focus_mode:
		return None

	_ensure_event_schedule(ctrl, now_ts)
	sched = ctrl.life.next_event_ts

	if ctrl._is_meeting_muted():
		if ctrl.life.meeting_camera_mischief and now_ts >= sched.get("meeting_cam", now_ts + 3600.0):
			_schedule_next(ctrl, "meeting_cam", now_ts)
			msg = _("開會中，{name}安靜地躡手躡腳走過「鏡頭前」，尾巴甩了一下又溜走！").format(name=ctrl.profile.name)
			ctrl._speak(msg, force=False)
			return {"event": "meeting_camera_walk", "narration": msg}
		return None

	# 2. 成長里程碑：滿 14 天正式成年，第一次成功跳上高書架並收進聲音相簿！
	days = ctrl.personality.state.companionship_days
	if days >= 14 and not ctrl.life.adult_jump_milestone_done:
		ctrl.life.adult_jump_milestone_done = True
		ctrl.audio.play("jump_desk", position=(0.3, 1.1), voice_pitch=_effective_pitch(ctrl), urgent=True)
		ctrl.audio.play("trill_greet", position=(0.3, 1.1), voice_pitch=_effective_pitch(ctrl))
		msg = _("成長里程碑！{name}長大變成俐落的成貓了，剛剛「咚！」地第一次成功跳上最高層的書架，得意地俯視整個房間！").format(
			name=ctrl.profile.name,
		)
		record_album_moment(ctrl, "adult_first_high_jump", _("長大第一次跳上高書架"), "jump_desk", msg, spot=WINDOW_SILL_SPOT)
		ctrl._speak(msg, force=True)
		ctrl.mark_dirty()
		return {"event": "adult_jump_milestone", "narration": msg}

	# 3. 久坐喝水提醒
	if ctrl.life.sedentary_reminder_enabled:
		if ctrl.life.active_session_start_ts <= 0.0:
			ctrl.life.active_session_start_ts = now_ts
		elif (
			(now_ts - ctrl.life.active_session_start_ts) >= ctrl.life.sedentary_threshold_min * 60.0
			and (now_ts - ctrl.life.last_water_nudge_ts) >= ctrl.life.sedentary_threshold_min * 60.0
		):
			ctrl.life.last_water_nudge_ts = now_ts
			msg = _("坐很久囉！{name}伸了一個大懶腰，走到水碗那裡叫你，順便提醒你起來喝口水。").format(name=ctrl.profile.name)
			ctrl.audio.play("meow_curious", position=_spot_pos(DOOR_SPOT), voice_pitch=_effective_pitch(ctrl))
			ctrl._speak(msg, force=False)
			return {"event": "sedentary_water_nudge", "narration": msg}

	# 4. 搶椅子持續擋路因果：還沒請牠下來前，牠就一直窩在你正中央呼嚕擋路
	if ctrl.life.seat_stolen and now_ts >= sched["seat_nag"]:
		_schedule_next(ctrl, "seat_nag", now_ts)
		ctrl.audio.play("purr_soft", position=(0.0, 0.15), voice_pitch=_effective_pitch(ctrl), acoustic_env="intimate")
		msg = _("{name}還霸佔著你的椅子正中央呼嚕擋路，按「請牠讓座」或「搖零食袋」把牠拐下來吧！").format(name=ctrl.profile.name)
		ctrl._speak(msg, force=False)
		return {"event": "seat_stolen_nag", "narration": msg}

	# 5. 偷喝你的水（每 4～9 小時）
	if now_ts >= sched["stolen_water"]:
		_schedule_next(ctrl, "stolen_water", now_ts)
		ctrl.life.last_stolen_water_ts = now_ts
		msg = _("明明自己的水碗還有水，{name}卻偷偷把頭伸進你的杯子裡「舔舔舔」偷喝水！").format(name=ctrl.profile.name)
		ctrl.audio.play("water_lap_cup", position=_spot_pos(LAP_SPOT), voice_pitch=_effective_pitch(ctrl))
		ctrl._speak(msg, force=False)
		return {"event": "stolen_user_water", "narration": msg}

	# 6. 生病／吐毛球（頻率最低；看過獸醫有 30 天保護期再降一半機率）
	if now_ts >= sched["hairball"]:
		is_risky = ctrl.life.hairball.needs_brushing(now_ts, today_date)
		vet_protected = now_ts < ctrl.life.vet_protected_until_ts
		scale = (0.45 if is_risky else 1.0) * (2.0 if vet_protected else 1.0)
		_schedule_next(ctrl, "hairball", now_ts, scale=scale)
		if is_risky and not vet_protected and (dt.hour >= 23 or dt.hour < 5) and not ctrl.life.hairball.carpet_hairball:
			ev = ctrl.life.hairball.trigger_cough(now_ts)
			ctrl.audio.play(str(ev["cue"]), position=_spot_pos(str(ev["spot"])), voice_pitch=_effective_pitch(ctrl))
			ctrl._speak(str(ev["narration"]), force=False)
			ctrl.mark_dirty()
			return ev

	# 7. 自動外出遊蕩（一天 1～2 次，硬上限最多 3 次；出門期間家裡完全靜音）
	if now_ts >= sched["wander_out"]:
		_schedule_next(ctrl, "wander_out", now_ts)
		if (
			ctrl.life.get_today_wander_count(today_str) < 3
			and 8 <= dt.hour < 22
			and not ctrl.life.new_home.active
		):
			mins = ctrl.rng.randint(8, 18)
			return send_cat_wandering(ctrl, duration_minutes=mins)

	# 8. 每週網購包裹紙箱送到（每 5～9 天）
	if now_ts >= sched["delivery_box"]:
		_schedule_next(ctrl, "delivery_box", now_ts)
		if not ctrl.life.delivery.active_box:
			arrived = ctrl.life.delivery.deliver_if_due(today_date, ctrl.rng)
			if arrived is not None:
				ctrl.audio.play("box_rustle", position=_spot_pos(CARDBOARD_SPOT), voice_pitch=_effective_pitch(ctrl))
				ctrl._speak(str(arrived["narration"]), force=False)
				ctrl.mark_dirty()
				return arrived

	# 9. 自動貓砂盆上廁所（每 3～5 小時，太久沒鏟會尿腳踏墊）
	if now_ts >= sched["auto_litter"]:
		_schedule_next(ctrl, "auto_litter", now_ts)
		return use_litter_box(ctrl)

	# 10. 自動搶位置（每 6～14 小時）
	if now_ts >= sched["seat_steal"]:
		_schedule_next(ctrl, "seat_steal", now_ts)
		if not ctrl.life.seat_stolen:
			ctrl.life.seat_stolen = True
			msg = _("你剛離開座位一下下，回來發現椅子已經被{name}霸佔得舒舒服服了！").format(name=ctrl.profile.name)
			ctrl.audio.play("purr_soft", position=(0.0, 0.15), voice_pitch=_effective_pitch(ctrl), acoustic_env="intimate")
			ctrl._speak(msg, force=False)
			ctrl.mark_dirty()
			return {"event": "seat_stolen", "narration": msg}

	# 11. 第二隻貓背景 3D 雙聲源同居互動（每 2～5 小時自然升溫雙貓感情值）
	if ctrl.life.second_cat.adopted and now_ts >= sched["second_cat_duo"]:
		_schedule_next(ctrl, "second_cat_duo", now_ts)
		if ctrl._is_cat_audible("normal"):
			return adopt_or_play_second_cat(ctrl)

	# 12. 幼貓專屬可愛日常（<14 天）：試圖跳高書架卻軟萌地滑下來
	if days < 14 and now_ts >= sched["kitten_jump"]:
		_schedule_next(ctrl, "kitten_jump", now_ts)
		if ctrl._is_cat_audible("normal"):
			ctrl.audio.play("clumsy_slip", position=_spot_pos(WALL_CORNER_SPOT), voice_pitch=_effective_pitch(ctrl))
			msg = _("還是小奶貓的{name}想跳上高書架，爬到一半小短腿打滑「咚！」掉回軟墊上，自己裝沒事舔起爪子。").format(
				name=ctrl.profile.name,
			)
			ctrl._speak(msg, force=False)
			return {"event": "kitten_jump_slip", "narration": msg}

	return None


def get_life_status_summary(ctrl: "CatController") -> str:
	"""回傳一段適合 NVDA 報讀的精簡進階生活狀態總覽。"""
	stage = ctrl.life.get_life_stage_spec(ctrl.personality.state.companionship_days)
	parts: List[str] = [_("成長階段：{stage}").format(stage=stage["label"])]
	if ctrl.life.new_home.active:
		parts.append(_("初到新家適應中（信任 {pct}%）").format(pct=ctrl.life.new_home.trust_score))
	if ctrl.life.litter.mat_accident:
		parts.append(_("腳踏墊需要清理"))
	if ctrl.life.hairball.carpet_hairball:
		parts.append(_("地毯有毛球待清"))
	if ctrl.life.seat_stolen:
		parts.append(_("椅子被牠佔走了"))
	if ctrl.life.delivery.active_box:
		parts.append(_("空紙箱：{box}").format(box=ctrl.life.delivery.box_name))
	if ctrl.life.alarm.enabled:
		parts.append(_("踩臉鬧鐘 {t}").format(t=ctrl.life.alarm.format_time()))
	if ctrl.life.second_cat.adopted:
		parts.append(_("室友貓：{n}").format(n=ctrl.life.second_cat.name))
	if ctrl.life.visiting.is_visiting(ctrl.clock()):
		parts.append(_("作客中：{n}").format(n=ctrl.life.visiting.guest_name))
	parts.append(_("聲音相簿 {cnt} 則").format(cnt=len(ctrl.life.album.entries)))
	return "｜".join(parts)
