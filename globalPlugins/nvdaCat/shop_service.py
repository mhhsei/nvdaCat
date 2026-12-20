"""房間商店交易、消耗品使用與分類跳轉服務。

把商店清單產生、金幣帳本報讀、購買與使用消耗品的交易邏輯從總控制器拆出，
讓主控制器更輕巧，也方便日後持續擴充更多區域、家具或商店活動。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from .cat_profile import ACCESSORY_CATALOG, DECOR_CATALOG, ROOM_DECOR_SLOTS
from .economy import (
	ACCESSORY_SHOP_PRICES,
	CONSUMABLE_CATALOG,
	DECOR_SHOP_META,
	FACILITY_CATALOG,
	ROOM_ZONES,
	ROOM_ZONE_ORDER,
)

if TYPE_CHECKING:
	from .interactions import CatController

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 商店數字鍵 1～5 快速跳轉分類定義：(分類顯示名稱, 對應的 action_id 前綴)
SHOP_CATEGORIES: Dict[int, Tuple[str, Tuple[str, ...]]] = {
	1: (_("房間擴建"), ("buy_zone:",)),
	2: (_("美味消耗品"), ("use_consumable:", "buy_consumable:")),
	3: (_("設施升級"), ("upgrade_facility:",)),
	4: (_("家具擺設"), ("buy_decor:",)),
	5: (_("可愛配飾"), ("buy_accessory:",)),
}


def find_shop_category_index(
	items: List[Tuple[str, str]],
	category_digit: int,
) -> Optional[Tuple[int, str]]:
	"""依照數字鍵 1～5 找出商店清單中該分類第一筆項目的索引位置與分類名稱。"""
	spec = SHOP_CATEGORIES.get(category_digit)
	if spec is None:
		return None
	label, prefixes = spec
	for idx, (action_id, _text) in enumerate(items):
		if action_id.startswith(prefixes):
			return idx, label
	return None


def get_wallet_report(ctrl: "CatController") -> str:
	"""報讀目前的金幣餘額、房間規模、舒適度與今日各項收入明細。"""
	with ctrl._lock:
		today = ctrl.personality.date_provider()
		ctrl.economy.ensure_daily_reset(today)
		es = ctrl.economy.state
		comfort = ctrl.economy.calculate_comfort_score(ctrl.world.state.placed_decor.values())
		zone_cnt = len([z for z in ROOM_ZONE_ORDER if z in es.unlocked_zones])
		slot_cnt = len(ctrl.economy.get_unlocked_slot_ids())
		msg = _(
			"目前金幣：{coins}（累計賺取 {earned}｜已花費 {spent}）。"
			"房間進度：{zones}/{total_zones} 區（{slots} 個擺設位），舒適度 {comfort}。"
			"今日工作收入：打字 {typing}/{typing_cap}、番茄鐘 {pomo} 次；"
			"今日陪伴收入：在線 {online}/{online_cap}、離線 {offline}/{offline_cap}；"
			"今日照顧與遊戲：{care}/{care_cap}。"
		).format(
			coins=es.coins,
			earned=es.total_coins_earned,
			spent=es.total_coins_spent,
			zones=zone_cnt,
			total_zones=len(ROOM_ZONE_ORDER),
			slots=slot_cnt,
			comfort=comfort,
			typing=es.daily_typing_coins,
			typing_cap=ctrl.economy.DAILY_TYPING_CAP,
			pomo=es.daily_pomodoro_count,
			online=es.daily_online_coins,
			online_cap=ctrl.economy.DAILY_ONLINE_CAP,
			offline=es.daily_offline_coins,
			offline_cap=ctrl.economy.DAILY_OFFLINE_CAP,
			care=es.daily_care_coins,
			care_cap=ctrl.economy.DAILY_CARE_CAP,
		)
		ctrl._speak(msg, force=True)
		return msg


def use_consumable(ctrl: "CatController", item_id: str) -> Dict[str, object]:
	"""使用 1 份背包裡的美味消耗品或替換貓抓板，產生真實即時效果。"""
	with ctrl._lock:
		res = ctrl.economy.consume_item(item_id)
		if not res.get("ok"):
			msg = _("這項消耗品庫存不夠了，先在商店買一份吧！")
			ctrl._speak(msg, force=True)
			return {"ok": False, "outcome": "out_of_stock", "narration": msg}

		now = ctrl.clock()
		spec = CONSUMABLE_CATALOG[item_id]
		s = ctrl.personality.state
		ctrl.personality.wake_up(now, reason="consumable")
		ctrl.personality.touch_companionship_day()
		s.last_interaction_ts = now
		s.jealous_active = False
		if s.hiding and item_id in ("freeze_dried_snack", "premium_tuna_can"):
			s.hiding = False
			s.hiding_reason = ""
			s.recovery_progress = 0

		old_pos, lap_pos = ctrl.personality.move_to_spot("lap")
		pitch = ctrl.profile.effective_voice_pitch
		ctrl.audio.play_moving("paw_dash", old_pos, lap_pos, voice_pitch=pitch, urgent=True)
		ctrl.audio.play(spec.cue, position=lap_pos, voice_pitch=pitch, urgent=True)
		if spec.followup_cue:
			ctrl.audio.play(spec.followup_cue, position=lap_pos, voice_pitch=pitch)

		if item_id == "freeze_dried_snack":
			s.mood = min(100, s.mood + 15)
			s.satiety = min(100, s.satiety + 10)
			s.affinity = min(100, s.affinity + 2)
			msg = _("{name}嚼著香酥雞肉凍乾，眼睛亮晶晶蹭過來！").format(name=ctrl.profile.name)
		elif item_id == "premium_tuna_can":
			s.satiety = 100
			s.mood = min(100, s.mood + 22)
			s.affinity = min(100, s.affinity + 3)
			ctrl.world.on_feed_meal()
			ctrl.personality.set_emotional_state("food_coma", 300.0, now)
			msg = _("{name}埋頭把頂級鮪魚罐頭吃光光，滿足地舔嘴唇發動大呼嚕！").format(name=ctrl.profile.name)
		elif item_id == "fresh_catnip_pack":
			s.catnip_until_ts = max(s.catnip_until_ts, now) + 180.0
			s.mood = min(100, s.mood + 24)
			s.affinity = min(100, s.affinity + 4)
			ctrl.personality.set_emotional_state("excited", 300.0, now)
			ctrl.personality.record_milestone("first_catnip")
			msg = _("{name}抱著特級新鮮貓草包打滾！接下來 3 分鐘肚肚隨便你摸！").format(name=ctrl.profile.name)
		else:
			ctrl.world.reset_scratcher_wear()
			s.mood = min(100, s.mood + 14)
			s.energy = max(10, s.energy - 3)
			msg = _("換上全新的清脆瓦楞貓抓板，{name}立刻趴上去爽快磨爪！").format(name=ctrl.profile.name)

		remain = int(res.get("remaining", 0))
		if remain > 0:
			msg += _("（剩餘 {qty} 份）").format(qty=remain)
		ctrl.save_state()
		ctrl._speak(msg, force=True)
		return {"ok": True, "item_id": item_id, "remaining": remain, "narration": msg}


def get_shop_menu_items(ctrl: "CatController") -> List[Tuple[str, str]]:
	"""產生「房間商店」分頁清單：帳本、背包使用、擴建(1)、消耗品(2)、設施(3)、家具(4)、配飾(5)。"""
	with ctrl._lock:
		es = ctrl.economy.state
		comfort = ctrl.economy.calculate_comfort_score(ctrl.world.state.placed_decor.values())
		items: List[Tuple[str, str]] = [
			(
				"shop_wallet_info",
				_("查看金幣帳本與今日收入（目前：{coins} 金幣｜舒適度 {comfort}｜按 1～5 跳分類）").format(
					coins=es.coins,
					comfort=comfort,
				),
			),
		]

		for item_id, spec in CONSUMABLE_CATALOG.items():
			qty = es.consumables.get(item_id, 0)
			if qty > 0:
				items.append((
					f"use_consumable:{item_id}",
					_("【背包使用】{name}（剩 {qty} 份）— {desc}").format(
						name=spec.name,
						qty=qty,
						desc=spec.description,
					),
				))

		for zid in ROOM_ZONE_ORDER:
			if zid in es.unlocked_zones:
				continue
			z_spec = ROOM_ZONES[zid]
			if z_spec.required_zone and z_spec.required_zone not in es.unlocked_zones:
				req_tag = _("需先擴建「{req}」").format(req=ROOM_ZONES[z_spec.required_zone].name)
			else:
				req_tag = _("可擴建")
			items.append((
				f"buy_zone:{zid}",
				_("【房間擴建】{name} — {price} 金幣（+{slots} 格、舒適 +{comfort}、{tag}）— {desc}").format(
					name=z_spec.name,
					price=z_spec.price,
					slots=len(z_spec.slot_ids),
					comfort=z_spec.comfort_bonus,
					tag=req_tag,
					desc=z_spec.description,
				),
			))

		for item_id, spec in CONSUMABLE_CATALOG.items():
			qty = es.consumables.get(item_id, 0)
			stock_tag = _("（庫存 {qty}）").format(qty=qty) if qty > 0 else ""
			items.append((
				f"buy_consumable:{item_id}",
				_("【美味消耗品】購買 {name} — {price} 金幣{stock} — {desc}").format(
					name=spec.name,
					price=spec.price,
					stock=stock_tag,
					desc=spec.description,
				),
			))

		for fid, f_spec in FACILITY_CATALOG.items():
			cur_lvl = ctrl.economy.get_facility_level(fid)
			if cur_lvl >= len(f_spec.tiers):
				top_tier = f_spec.tiers[-1]
				items.append((
					f"upgrade_facility:{fid}",
					_("【設施升級】{base}：{name}（已滿級）— {desc}").format(
						base=f_spec.base_name,
						name=top_tier.name,
						desc=top_tier.description,
					),
				))
			else:
				nxt = f_spec.tiers[cur_lvl]
				items.append((
					f"upgrade_facility:{fid}",
					_("【設施升級】{base}升至「{name}」— {price} 金幣 — {desc}").format(
						base=f_spec.base_name,
						name=nxt.name,
						price=nxt.price,
						desc=nxt.description,
					),
				))

		unowned_decors: List[Tuple[str, str]] = []
		owned_decors: List[Tuple[str, str]] = []
		for did, meta in DECOR_SHOP_META.items():
			if did == "starter_box" or did not in DECOR_CATALOG:
				continue
			d_spec = DECOR_CATALOG[did]
			price, d_comfort, req_zone = meta
			if did in es.owned_decors:
				owned_decors.append((
					f"buy_decor:{did}",
					_("【家具擺設】{name}（已擁有，舒適 +{comfort}）— {desc}").format(
						name=d_spec.name,
						comfort=d_comfort,
						desc=d_spec.description,
					),
				))
			else:
				zone_note = (
					_("需「{z}」").format(z=ROOM_ZONES[req_zone].name)
					if req_zone and req_zone not in es.unlocked_zones
					else _("可購買")
				)
				unowned_decors.append((
					f"buy_decor:{did}",
					_("【家具擺設】{name} — {price} 金幣（舒適 +{comfort}、{note}）— {desc}").format(
						name=d_spec.name,
						price=price,
						comfort=d_comfort,
						note=zone_note,
						desc=d_spec.description,
					),
				))
		items.extend(unowned_decors)
		items.extend(owned_decors)

		for acc_id, price in ACCESSORY_SHOP_PRICES.items():
			acc_label, _cue = ACCESSORY_CATALOG[acc_id]
			if acc_id in es.owned_accessories:
				items.append((f"buy_accessory:{acc_id}", _("【可愛配飾】{name}（已擁有）").format(name=acc_label)))
			else:
				items.append((f"buy_accessory:{acc_id}", _("【可愛配飾】{name} — {price} 金幣").format(name=acc_label, price=price)))

		return items


def _speak_shop_fail(ctrl: "CatController", action_id: str, msg: str) -> Dict[str, object]:
	"""統一處理商店購買失敗時的語音提示與回傳格式。"""
	ctrl._speak(msg, force=True)
	return {"action": action_id, "ok": False, "narration": msg}


def execute_shop_action(ctrl: "CatController", action_id: str) -> Dict[str, object]:
	"""執行商店查詢、房間擴建、家具／配飾買斷、設備升級與消耗品買用。"""
	if action_id == "shop_wallet_info":
		return {"action": action_id, "ok": True, "narration": get_wallet_report(ctrl)}
	if action_id.startswith("use_consumable:"):
		return {"action": action_id, **use_consumable(ctrl, action_id.split(":", 1)[1])}

	with ctrl._lock:
		pitch = ctrl.profile.effective_voice_pitch

		if action_id.startswith("buy_zone:"):
			zone_id = action_id.split(":", 1)[1]
			res = ctrl.economy.purchase_zone(zone_id)
			if not res.get("ok"):
				reason = res.get("reason")
				if reason == "already_unlocked":
					msg = _("這個房間區域已經擴建好囉！")
				elif reason == "missing_prerequisite":
					msg = _("需要先擴建「{req}」，才能繼續打通這個區域喔！").format(req=res.get("required_name", ""))
				elif reason == "insufficient_coins":
					msg = _("金幣不夠喔！還差 {needed} 金幣，多打字、開番茄鐘或陪牠就能存到！").format(needed=res.get("needed", 0))
				else:
					msg = _("找不到這個房間擴建項目。")
				return _speak_shop_fail(ctrl, action_id, msg)

			z_spec = res["spec"]
			ctrl.audio.set_room_scale(ctrl.economy.get_room_acoustic_scale())
			ctrl.personality.record_milestone("first_purchase")
			ctrl.personality.record_milestone("first_room_expansion")
			ctrl.audio.play("welcome_home", position=(0.0, 1.0), voice_pitch=pitch, urgent=True)
			if z_spec.ambient_cue:
				ctrl.audio.play(z_spec.ambient_cue, position=(0.5, 1.6), voice_pitch=pitch, acoustic_env="room_reverb")
			ctrl.save_state()
			msg = _("{story}（已擴建，剩餘 {coins} 金幣）").format(
				story=z_spec.unlock_story,
				coins=ctrl.economy.state.coins,
			)
			ctrl._speak(msg, force=True)
			return {"action": action_id, "ok": True, "zone_id": zone_id, "narration": msg}

		if action_id.startswith("buy_decor:"):
			decor_id = action_id.split(":", 1)[1]
			res = ctrl.economy.purchase_decor(decor_id)
			if not res.get("ok"):
				reason = res.get("reason")
				if reason == "already_owned":
					msg = _("你已經擁有這件家具擺設囉，可以去「佈置主房間」替換位置。")
				elif reason == "zone_locked":
					msg = _("這件家具需要擺在「{req}」，先擴建該區域再來買吧！").format(req=res.get("required_name", ""))
				elif reason == "insufficient_coins":
					msg = _("金幣不夠喔！還差 {needed} 金幣就能帶回家了！").format(needed=res.get("needed", 0))
				else:
					msg = _("找不到這件家具擺設。")
				return _speak_shop_fail(ctrl, action_id, msg)

			if decor_id not in ctrl.world.state.unlocked_decor:
				ctrl.world.state.unlocked_decor.append(decor_id)
			d_spec = DECOR_CATALOG[decor_id]
			ctrl.personality.record_milestone("first_purchase")

			allowed_slots = ctrl.economy.get_unlocked_slot_ids()
			preferred_order = [s for s in d_spec.preferred_slots if s in allowed_slots] + [
				s for s in allowed_slots if s not in d_spec.preferred_slots
			]
			auto_slot = next((cand for cand in preferred_order if cand not in ctrl.world.state.placed_decor), "")
			if auto_slot:
				ctrl.world.place_decor(
					auto_slot,
					decor_id,
					allowed_slots=allowed_slots,
					allowed_decors=ctrl.economy.state.owned_decors,
				)
				slot_label, pos = ROOM_DECOR_SLOTS[auto_slot]
				ctrl.audio.play(d_spec.cue, position=pos, voice_pitch=pitch, acoustic_env=d_spec.acoustic_env, urgent=True)
				msg = _("購買成功！「{item}」已自動擺進「{slot}」，剩餘 {coins} 金幣！").format(
					item=d_spec.name,
					slot=slot_label,
					coins=ctrl.economy.state.coins,
				)
			else:
				ctrl.audio.play("collar_bell", position=(0.0, 0.7), urgent=True)
				msg = _("已買下「{item}」（目前格位已滿，可至生活與設定頁「佈置主房間」替換），剩餘 {coins} 金幣。").format(
					item=d_spec.name,
					coins=ctrl.economy.state.coins,
				)
			ctrl.save_state()
			ctrl._speak(msg, force=True)
			return {"action": action_id, "ok": True, "decor_id": decor_id, "auto_slot": auto_slot, "narration": msg}

		if action_id.startswith("buy_accessory:"):
			acc_id = action_id.split(":", 1)[1]
			res = ctrl.economy.purchase_accessory(acc_id)
			if not res.get("ok"):
				reason = res.get("reason")
				if reason == "already_owned":
					msg = _("你已經買過這款配飾了，去生活與設定頁「更換可愛配飾」就能戴上！")
				elif reason == "insufficient_coins":
					msg = _("金幣不夠喔！還差 {needed} 金幣！").format(needed=res.get("needed", 0))
				else:
					msg = _("找不到這款配飾。")
				return _speak_shop_fail(ctrl, action_id, msg)

			ctrl.profile.preferences.accessory = acc_id
			ctrl.personality.record_milestone("first_purchase")
			acc_label, cue = ACCESSORY_CATALOG[acc_id]
			if cue:
				ctrl.audio.play(cue, position=(0.0, 0.4), urgent=True, gain_scale=0.7)
			else:
				ctrl.audio.play("nuzzle_purr", position=(0.0, 0.4), voice_pitch=pitch, urgent=True)
			ctrl.save_state()
			msg = _("購買成功！已立刻幫{name}戴上「{label}」，剩餘 {coins} 金幣！").format(
				name=ctrl.profile.name,
				label=acc_label,
				coins=ctrl.economy.state.coins,
			)
			ctrl._speak(msg, force=True)
			return {"action": action_id, "ok": True, "accessory": acc_id, "narration": msg}

		if action_id.startswith("upgrade_facility:"):
			fid = action_id.split(":", 1)[1]
			res = ctrl.economy.upgrade_facility(fid)
			if not res.get("ok"):
				reason = res.get("reason")
				if reason == "max_level":
					msg = _("這項居家設備已經升到最高級囉！")
				elif reason == "insufficient_coins":
					msg = _("金幣不夠喔！還差 {needed} 金幣才能升級設備！").format(needed=res.get("needed", 0))
				else:
					msg = _("找不到這項居家設備。")
				return _speak_shop_fail(ctrl, action_id, msg)

			tier = res["tier"]
			ctrl.personality.record_milestone("first_purchase")
			cue_map = {"bowl": "bowl_clink", "water": "fountain_water", "litter": "litter_scoop"}
			ctrl.audio.play(cue_map.get(fid, "collar_bell"), position=(-1.2, -0.5), urgent=True)
			ctrl.save_state()
			msg = _("設備升級完成！已換成「{name}」（{desc}），剩餘 {coins} 金幣！").format(
				name=tier.name,
				desc=tier.description,
				coins=ctrl.economy.state.coins,
			)
			ctrl._speak(msg, force=True)
			return {"action": action_id, "ok": True, "facility_id": fid, "level": tier.tier, "narration": msg}

		if action_id.startswith("buy_consumable:"):
			item_id = action_id.split(":", 1)[1]
			res = ctrl.economy.purchase_consumable(item_id, 1)
			if not res.get("ok"):
				msg = (
					_("金幣不夠喔！還差 {needed} 金幣！").format(needed=res.get("needed", 0))
					if res.get("reason") == "insufficient_coins"
					else _("找不到這項消耗品。")
				)
				return _speak_shop_fail(ctrl, action_id, msg)

			spec = res["spec"]
			ctrl.personality.record_milestone("first_purchase")
			ctrl.audio.play("treat_bag", position=(0.0, 0.5), urgent=True)
			ctrl.save_state()
			msg = _("已購買 1 份「{name}」（目前庫存 {qty} 份），剩餘 {coins} 金幣！").format(
				name=spec.name,
				qty=res.get("qty", 1),
				coins=ctrl.economy.state.coins,
			)
			ctrl._speak(msg, force=True)
			return {"action": action_id, "ok": True, "item_id": item_id, "qty": res.get("qty", 1), "narration": msg}

	return {"action": action_id, "ok": False, "narration": ""}
